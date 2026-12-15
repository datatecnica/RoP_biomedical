"""Data preparation and evaluation for the split–merge DP mixture (issue #2).

Steps (the fit itself is scripts/dpmm_subclusters.jl, run as a separate process):

    simulate  Gaussian mixture with known clusters and Zipf-like sizes, to
              check that the sampler recovers them (writes X.npy, gt.npy).
    prepare   Full release: drop identical vectors (identical texts), build
              one cosine kNN graph on the unique vectors, and from it a 10D
              UMAP (for the fit) and a 2D UMAP (for display).
    umap-gpu  The same two UMAP fits on a GPU with RAPIDS cuML, from the kNN graph
              that prepare saved (or, for a plain matrix, a kNN graph built on
              the GPU). Writes to its own folder, next to the CPU outputs.
    evaluate  Compare a fit's labels with ground truth or with another
              partition of the same rows (AMI/ARI, nesting, cluster counts).

    python scripts/topic_bnp.py simulate --out /work/bnp/sim --n 100000 --d 10 --k 200
    python scripts/topic_bnp.py prepare --data-dir /work/data/biolord-clean --out /work/bnp/full
    python scripts/topic_bnp.py umap-gpu --data /work/data/biolord-clean/embeddings.npy --prep-dir /work/bnp/full --out /work/bnp/full_gpu
    python scripts/topic_bnp.py evaluate --labels A.npy --other B.npy
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path

import numpy as np


def cmd_simulate(a: argparse.Namespace) -> None:
    rng = np.random.default_rng(a.seed)
    w = 1.0 / np.arange(1, a.k + 1) ** a.zipf
    w /= w.sum()
    gt = rng.choice(a.k, size=a.n, p=w)
    means = rng.normal(0, a.spread, size=(a.k, a.d))
    X = np.empty((a.n, a.d), dtype="float32")
    for k in range(a.k):
        idx = np.flatnonzero(gt == k)
        A = rng.normal(0, 1, size=(a.d, a.d)) / np.sqrt(a.d)
        L = A * rng.uniform(0.5, 1.5, size=a.d)
        X[idx] = means[k] + rng.normal(0, 1, size=(len(idx), a.d)) @ L.T
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    np.save(out / "X.npy", X)
    np.save(out / "gt.npy", (gt + 1).astype("int32"))
    meta = {"n": a.n, "d": a.d, "k": a.k, "k_present": int(len(np.unique(gt))), "zipf": a.zipf,
            "spread": a.spread, "seed": a.seed, "smallest": int(np.bincount(gt).min()),
            "largest": int(np.bincount(gt).max())}
    (out / "simulate.json").write_text(json.dumps(meta, indent=1))
    print(meta)


def cmd_prepare(a: argparse.Namespace) -> None:
    import faulthandler
    faulthandler.enable()  # a crash inside numba otherwise ends the run without a trace
    import umap
    from umap.umap_ import nearest_neighbors

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    X = np.load(Path(a.data_dir) / "embeddings.npy", mmap_mode="r")
    n = X.shape[0]
    if (out / "knn_dist.npy").exists():  # resume after an interrupted run
        unique_rows = np.load(out / "unique_rows.npy")
        knn_idx, knn_dist = np.load(out / "knn_idx.npy"), np.load(out / "knn_dist.npy")
        V = np.ascontiguousarray(X[unique_rows], dtype="float32")
        print(f"resumed: {len(unique_rows)} unique vectors, kNN graph loaded", flush=True)
    else:
        t0 = time.time()
        first: dict[bytes, int] = {}
        inverse = np.empty(n, dtype="int64")
        reps: list[int] = []
        for s in range(0, n, 100_000):
            block = np.ascontiguousarray(X[s:s + 100_000])
            for j, row in enumerate(block):
                h = hashlib.blake2b(row.tobytes(), digest_size=16).digest()
                u = first.get(h)
                if u is None:
                    u = first[h] = len(reps)
                    reps.append(s + j)
                inverse[s + j] = u
        unique_rows = np.asarray(reps, dtype="int64")
        np.save(out / "unique_rows.npy", unique_rows)
        np.save(out / "inverse.npy", inverse)
        print(f"{n} rows, {len(unique_rows)} unique vectors ({100 * (1 - len(unique_rows) / n):.1f}% duplicates) "
              f"in {time.time() - t0:.0f}s", flush=True)

        V = np.ascontiguousarray(X[unique_rows], dtype="float32")  # unique_rows is increasing
        t0 = time.time()
        knn_idx, knn_dist, _ = nearest_neighbors(V, n_neighbors=a.n_neighbors, metric="cosine", metric_kwds={},
                                                 angular=False, random_state=None, low_memory=True,
                                                 n_jobs=a.jobs, verbose=True)
        np.save(out / "knn_idx.npy", knn_idx)
        np.save(out / "knn_dist.npy", knn_dist)
        print(f"kNN graph ({a.n_neighbors} neighbours) in {time.time() - t0:.0f}s", flush=True)

    timings = {}
    for name, dims, min_dist in (("umap10d", 10, 0.0), ("umap2d", 2, 0.1)):
        if (out / f"{name}.npy").exists():
            continue
        t0 = time.time()
        U = umap.UMAP(n_components=dims, n_neighbors=a.n_neighbors, min_dist=min_dist, metric="cosine",
                      precomputed_knn=(knn_idx, knn_dist, None), n_jobs=a.jobs, low_memory=True,
                      verbose=True).fit_transform(V)
        np.save(out / f"{name}.npy", U.astype("float32"))
        timings[name] = round(time.time() - t0)
        print(f"{name} in {timings[name]}s", flush=True)
    meta = {"data_dir": a.data_dir, "rows": int(n), "unique": int(len(unique_rows)),
            "n_neighbors": a.n_neighbors, "metric": "cosine", "umap10d_min_dist": 0.0,
            "umap2d_min_dist": 0.1, "random_state": None, "seconds": timings,
            "note": "unique_rows[i] is the release row of unique vector i; inverse[row] is its unique index"}
    (out / "prepare.json").write_text(json.dumps(meta, indent=1))


def cmd_umap_gpu(a: argparse.Namespace) -> None:
    import faulthandler
    faulthandler.enable()
    import scipy.sparse as sp
    import cuml
    from cuml.manifold import UMAP

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    X = np.load(a.data, mmap_mode="r")
    graph = None
    if a.prep_dir:
        prep = Path(a.prep_dir)
        rows = np.load(prep / "unique_rows.npy")
        idx, dist = np.load(prep / "knn_idx.npy"), np.load(prep / "knn_dist.npy")
        V = np.ascontiguousarray(X[rows], dtype="float32")
        n, k = idx.shape
        # The CPU run's graph: cosine distances to the 30 nearest unique vectors (self first, at 0).
        graph = sp.csr_matrix((dist.ravel().astype("float32"), idx.ravel().astype("int64"),
                               np.arange(0, n * k + 1, k)), shape=(n, n))
        print(f"{n} unique vectors, precomputed {k}-neighbour graph", flush=True)
    else:
        V = np.ascontiguousarray(X, dtype="float32")
        k = a.n_neighbors
        print(f"{len(V)} vectors, kNN graph built by cuML", flush=True)
    timings = {}
    for name, dims, min_dist in (("umap10d", 10, 0.0), ("umap2d", 2, 0.1)):
        t0 = time.time()
        U = UMAP(n_components=dims, n_neighbors=k, min_dist=min_dist, metric="cosine",
                 init="spectral", verbose=True).fit_transform(V, knn_graph=graph)
        U = np.asarray(U.get() if hasattr(U, "get") else U, dtype="float32")
        if not np.isfinite(U).all():
            raise SystemExit(f"{name}: non-finite coordinates")
        np.save(out / f"{name}.npy", U)
        timings[name] = round(time.time() - t0)
        print(f"{name} in {timings[name]}s", flush=True)
    meta = {"data": a.data, "prep_dir": a.prep_dir, "rows": int(len(V)), "n_neighbors": int(k),
            "metric": "cosine", "init": "spectral", "umap10d_min_dist": 0.0, "umap2d_min_dist": 0.1,
            "random_state": None, "implementation": f"cuml {cuml.__version__}", "seconds": timings}
    (out / "umap_gpu.json").write_text(json.dumps(meta, indent=1))


def cmd_evaluate(a: argparse.Namespace) -> None:
    from sklearn.metrics import adjusted_mutual_info_score, adjusted_rand_score

    x = np.load(a.labels).ravel()
    y = np.load(a.other).ravel()
    if len(x) != len(y):
        raise SystemExit(f"length mismatch: {len(x)} vs {len(y)}")
    ok = (x >= 0) & (y >= 0)
    x, y = x[ok], y[ok]

    def nest(p, q):  # share of elements in their p-group's majority q-group
        import pandas as pd
        return float(pd.crosstab(p, q).max(axis=1).sum() / len(p))

    res = {"n": int(len(x)), "clusters": int(len(np.unique(x))), "other_clusters": int(len(np.unique(y))),
           "ami": float(adjusted_mutual_info_score(x, y)), "ari": float(adjusted_rand_score(x, y)),
           "labels_within_other": nest(x, y), "other_within_labels": nest(y, x)}
    print(json.dumps(res, indent=1))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("simulate")
    s.add_argument("--out", required=True)
    s.add_argument("--n", type=int, default=100_000)
    s.add_argument("--d", type=int, default=10)
    s.add_argument("--k", type=int, default=200)
    s.add_argument("--zipf", type=float, default=0.8, help="cluster sizes ∝ rank^-zipf")
    s.add_argument("--spread", type=float, default=6.0, help="sd of cluster means (cluster sd ~1)")
    s.add_argument("--seed", type=int, default=0)
    s.set_defaults(func=cmd_simulate)
    s = sub.add_parser("prepare")
    s.add_argument("--data-dir", required=True, help="folder with the run's embeddings.npy")
    s.add_argument("--out", required=True)
    s.add_argument("--n-neighbors", type=int, default=30)
    s.add_argument("--jobs", type=int, default=32)
    s.set_defaults(func=cmd_prepare)
    s = sub.add_parser("umap-gpu")
    s.add_argument("--data", required=True, help="N×D float matrix (.npy)")
    s.add_argument("--prep-dir", help="prepare's output: use its unique rows and kNN graph")
    s.add_argument("--out", required=True)
    s.add_argument("--n-neighbors", type=int, default=30, help="without --prep-dir")
    s.set_defaults(func=cmd_umap_gpu)
    s = sub.add_parser("evaluate")
    s.add_argument("--labels", required=True)
    s.add_argument("--other", required=True, help="ground truth or another partition, same row order")
    s.set_defaults(func=cmd_evaluate)
    a = p.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()
