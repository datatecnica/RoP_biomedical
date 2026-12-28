"""Data preparation and evaluation for the split–merge DP mixture (issue #2).

Steps (the fit itself is scripts/dpmm_subclusters.jl, run as a separate process):

    simulate  Gaussian mixture with known clusters and Zipf-like sizes, to
              check that the sampler recovers them (writes X.npy, gt.npy).
    prepare   Full release: drop identical vectors (identical texts), build
              one cosine kNN graph on the unique vectors, and from it a 10D
              UMAP (for the fit) and a 2D UMAP (for display).
    select    A release bundle (v2026.12+): active rows only, identical vectors merged,
              and the fit set: every unique vector with a non-OMOP element plus a
              sample of OMOP-only vectors stratified by OMOP domain (OMOP otherwise
              swamps the fit). Every element is assigned after the fit.
    umap-gpu  The same two UMAP fits on a GPU with RAPIDS cuML, from the kNN graph
              that prepare saved (or, for a plain matrix, a kNN graph built on
              the GPU). Writes to its own folder, next to the CPU outputs.
    fit-input The fit set's rows of the 10D UMAP (select's fit.npy), for the Julia fit.
    assign    Every unique vector, and so every active element, to the cluster with
              the highest posterior: weight × Gaussian density, with each cluster's
              mean and covariance from its fitted members under the fit's prior.
    vi        For comparison: the truncated variational DP mixture (as figure_topics.py's
              umap10d-dpmm) on the same fit set, then every unique vector.
    ivf-cells For comparison: each unique vector's cell in the release's FAISS IVF index.
    compare   Pairwise AMI, ARI and nesting over active elements for several partitions
              and the elements' source.
    stability Per cluster of one partition: its best Jaccard match in each other partition
              (other chains or seeds) and the share of it that all of them keep together.
    summary   What one fit's clusters hold (sources, OMOP share, sample names).
    naming-input  A fit in figure_topics.py's `cluster` layout, so its `phrases` step and
              the naming that reads phrases.csv run unchanged.
    evaluate  Compare a fit's labels with ground truth or with another
              partition of the same rows (AMI/ARI, nesting, cluster counts).

    python scripts/topic_bnp.py simulate --out /work/bnp/sim --n 100000 --d 10 --k 200
    python scripts/topic_bnp.py prepare --data-dir /work/data/biolord-clean --out /work/bnp/full
    python scripts/topic_bnp.py select --bundle /work/v2026.12/rop_v2026.12_run9 --out /work/bnp/v2026.12 --omop-cap 100000
    python scripts/topic_bnp.py umap-gpu --data /work/v2026.12/rop_v2026.12_run9/embeddings.npy --rows /work/bnp/v2026.12/unique_rows.npy --out /work/bnp/v2026.12
    python scripts/topic_bnp.py umap-gpu --data /work/data/biolord-clean/embeddings.npy --prep-dir /work/bnp/full --out /work/bnp/full_gpu
    python scripts/topic_bnp.py fit-input --sel /work/bnp/v2026.12
    python scripts/topic_bnp.py assign --sel /work/bnp/v2026.12 --fit /work/bnp/v2026.12/fit_ps0.1_s1
    python scripts/topic_bnp.py vi --sel /work/bnp/v2026.12 --out /work/bnp/v2026.12/vi_k300_s0
    python scripts/topic_bnp.py ivf-cells --sel /work/bnp/v2026.12 --index <release>.faiss --out /work/bnp/v2026.12/ivf
    python scripts/topic_bnp.py compare --sel /work/bnp/v2026.12 --out compare.csv dpmm=/work/bnp/v2026.12/i3000_ps0.1_s2 vi=...
    python scripts/topic_bnp.py stability --sel /work/bnp/v2026.12 --out stability_dpmm.csv s2=/work/bnp/v2026.12/i3000_ps0.1_s2 s1=... s3=...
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


def _dedup(X, rows: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """unique_rows (the first row of each distinct vector, increasing) and, for each of rows, its unique index."""
    first: dict[bytes, int] = {}
    inverse = np.empty(len(rows), dtype="int64")
    reps: list[int] = []
    for s in range(0, len(rows), 100_000):
        r = rows[s:s + 100_000]
        block = np.ascontiguousarray(X[r[0]:r[-1] + 1])[r - r[0]]
        for j, row in enumerate(block):
            h = hashlib.blake2b(row.tobytes(), digest_size=16).digest()
            u = first.get(h)
            if u is None:
                u = first[h] = len(reps)
                reps.append(int(r[j]))
            inverse[s + j] = u
    return np.asarray(reps, dtype="int64"), inverse


def cmd_select(a: argparse.Namespace) -> None:
    import duckdb
    import pandas as pd

    b, out = Path(a.bundle), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    el = duckdb.connect().execute(f"""
        SELECT file_row_number AS row, source_authority AS auth, coalesce(is_active, true) AS active,
               coalesce(metadata_variants[1].omop_domain_id, '') AS domain
        FROM read_parquet('{b / "elements.parquet"}', file_row_number = true) ORDER BY row""").df()
    X = np.load(b / "embeddings.npy", mmap_mode="r")
    if len(X) != len(el):
        raise SystemExit(f"embeddings.npy has {len(X)} rows, elements.parquet {len(el)}")
    rows = el.row[el.active].to_numpy()
    t0 = time.time()
    unique_rows, inv = _dedup(X, rows)
    inverse = np.full(len(el), -1, dtype="int64")  # -1: deprecated row, not clustered
    inverse[rows] = inv
    print(f"{len(rows)} active rows, {len(unique_rows)} unique vectors "
          f"({100 * (1 - len(unique_rows) / len(rows)):.1f}% duplicates) in {time.time() - t0:.0f}s", flush=True)

    m = pd.DataFrame({"u": inv, "omop": el.auth.to_numpy()[rows] == "OMOP", "domain": el.domain.to_numpy()[rows]})
    g = m.groupby("u").agg(omop_only=("omop", "all"), domain=("domain", "first"))
    keep = g.index[~g.omop_only].to_numpy()
    omop = g[g.omop_only]
    rng = np.random.default_rng(a.seed)
    share = a.omop_cap / max(len(omop), 1)
    picked = []
    for dom, grp in omop.groupby("domain"):
        n = min(len(grp), int(round(len(grp) * share)))
        picked.append(rng.choice(grp.index.to_numpy(), n, replace=False))
    picked = np.concatenate(picked) if picked else np.array([], dtype="int64")
    fit = np.sort(np.concatenate([keep, picked])).astype("int64")
    np.save(out / "unique_rows.npy", unique_rows)
    np.save(out / "inverse.npy", inverse)
    np.save(out / "fit.npy", fit)
    meta = {"bundle": str(b), "rows": int(len(el)), "active": int(len(rows)), "unique": int(len(unique_rows)),
            "fit": int(len(fit)), "fit_non_omop": int(len(keep)), "fit_omop_sample": int(len(picked)),
            "omop_only_unique": int(len(omop)), "omop_cap": a.omop_cap, "seed": a.seed,
            "omop_sample_by_domain": {str(k): int(v) for k, v in g.loc[picked].domain.value_counts().items()},
            "note": "unique_rows[u]: release row of unique vector u; inverse[row]: its u (-1 if deprecated); "
                    "fit: the u's the mixture is fitted on"}
    (out / "select.json").write_text(json.dumps(meta, indent=1))
    print(json.dumps({k: v for k, v in meta.items() if k != "omop_sample_by_domain"}), flush=True)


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
        rows = np.load(a.rows) if a.rows else None
        V = np.ascontiguousarray(X if rows is None else X[rows], dtype="float32")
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
    meta = {"data": a.data, "prep_dir": a.prep_dir, "rows_file": a.rows, "rows": int(len(V)), "n_neighbors": int(k),
            "metric": "cosine", "init": "spectral", "umap10d_min_dist": 0.0, "umap2d_min_dist": 0.1,
            "random_state": None, "implementation": f"cuml {cuml.__version__}", "seconds": timings}
    (out / "umap_gpu.json").write_text(json.dumps(meta, indent=1))


def cmd_fit_input(a: argparse.Namespace) -> None:
    d = Path(a.sel)
    U = np.load(d / "umap10d.npy")
    fit = np.load(d / "fit.npy")
    np.save(d / "fit_umap10d.npy", np.ascontiguousarray(U[fit], dtype="float32"))
    print(f"fit_umap10d.npy: {len(fit)} of {len(U)} unique vectors", flush=True)


def cmd_assign(a: argparse.Namespace) -> None:
    d, f = Path(a.sel), Path(a.fit)
    U = np.load(d / "umap10d.npy").astype("float64")
    fit = np.load(d / "fit.npy")
    lab = np.load(f / "labels.npy").ravel()
    run = json.loads((f / "run.json").read_text())
    X = U[fit]
    if len(lab) != len(X):
        raise SystemExit(f"{len(lab)} labels for {len(X)} fit vectors")
    D = X.shape[1]
    # The prior of scripts/dpmm_subclusters.jl: NIW centred on the fit data.
    kappa0, nu0 = float(run["kappa"]), float(run["nu"])
    m0 = X.mean(0)
    psi0 = float(run["prior_scale"]) * (nu0 - D - 1) * np.cov(X, rowvar=False)
    ks, counts = np.unique(lab, return_counts=True)
    logw = np.log(counts / counts.sum())
    mus, chols, logdets = [], [], []
    for k in ks:
        Xk = X[lab == k]
        n, xb = len(Xk), Xk.mean(0)
        S = (Xk - xb).T @ (Xk - xb)
        kn, nn = kappa0 + n, nu0 + n
        mu = (kappa0 * m0 + n * xb) / kn
        psi = psi0 + S + (kappa0 * n / kn) * np.outer(xb - m0, xb - m0)
        cov = psi / (nn - D - 1)  # posterior mean of the covariance
        L = np.linalg.cholesky(cov)
        mus.append(mu); chols.append(L); logdets.append(2 * np.log(np.diag(L)).sum())
    best = np.empty(len(U), dtype="int32")
    best_lp = np.full(len(U), -np.inf)
    for i, k in enumerate(ks):
        for s in range(0, len(U), 200_000):
            z = np.linalg.solve(chols[i], (U[s:s + 200_000] - mus[i]).T)
            lp = logw[i] - 0.5 * (logdets[i] + (z * z).sum(0))
            better = lp > best_lp[s:s + 200_000]
            best_lp[s:s + 200_000][better] = lp[better]
            best[s:s + 200_000][better] = k
    agree = float((best[fit] == lab).mean())
    inv = np.load(d / "inverse.npy")
    rows = np.where(inv >= 0, best[np.clip(inv, 0, None)], -1).astype("int32")
    np.save(f / "labels_unique.npy", best)
    np.save(f / "labels_rows.npy", rows)  # per release row; -1 for deprecated rows
    sizes = np.bincount(rows[rows >= 0] - rows[rows >= 0].min())
    res = {"clusters": int(len(ks)), "fit_vectors_keeping_their_cluster": round(agree, 4),
           "elements": int((rows >= 0).sum()), "largest_cluster": int(sizes.max()),
           "clusters_without_elements": int(len(ks) - len(np.unique(rows[rows >= 0])))}
    (f / "assign.json").write_text(json.dumps(res, indent=1))
    print(json.dumps(res), flush=True)


def _write_partition(d: Path, f: Path, best: np.ndarray, info: dict) -> None:
    """labels_unique.npy, labels_rows.npy (-1 for deprecated rows) and run.json, as assign writes."""
    inv = np.load(d / "inverse.npy")
    rows = np.where(inv >= 0, best[np.clip(inv, 0, None)], -1).astype("int32")
    f.mkdir(parents=True, exist_ok=True)
    np.save(f / "labels_unique.npy", best.astype("int32"))
    np.save(f / "labels_rows.npy", rows)
    info = {**info, "clusters": int(len(np.unique(best))), "elements": int((rows >= 0).sum())}
    (f / "run.json").write_text(json.dumps(info, indent=1))
    print(json.dumps(info), flush=True)


def cmd_vi(a: argparse.Namespace) -> None:
    from sklearn.mixture import BayesianGaussianMixture

    d = Path(a.sel)
    U = np.load(d / "umap10d.npy").astype("float64")
    X = U[np.load(d / "fit.npy")]
    t = time.time()
    # As figure_topics.py's umap10d-dpmm: truncated DP, full covariances, k-means init.
    m = BayesianGaussianMixture(n_components=a.k, covariance_type="full",
                                weight_concentration_prior_type="dirichlet_process",
                                weight_concentration_prior=a.alpha, init_params="kmeans",
                                max_iter=a.max_iter, tol=1e-3, random_state=a.seed).fit(X)
    best = np.concatenate([m.predict(U[s:s + 200_000]) for s in range(0, len(U), 200_000)])
    _write_partition(d, Path(a.out), best, {
        "method": "variational DP (sklearn BayesianGaussianMixture)", "truncation": a.k,
        "alpha": a.alpha, "seed": a.seed, "max_iter": a.max_iter, "converged": bool(m.converged_),
        "n_iter": int(m.n_iter_), "fit_vectors": int(len(X)), "seconds": round(time.time() - t, 1)})


def cmd_ivf_cells(a: argparse.Namespace) -> None:
    import faiss

    d = Path(a.sel)
    sel = json.loads((d / "select.json").read_text())
    loaded = faiss.read_index(a.index)  # keep a reference: the IVF part points into it
    index = faiss.extract_index_ivf(loaded)
    E = np.load(Path(sel["bundle"]) / "embeddings.npy", mmap_mode="r")
    u = np.load(d / "unique_rows.npy")
    best = np.empty(len(u), dtype="int64")
    for s in range(0, len(u), 100_000):
        _, c = index.quantizer.search(np.ascontiguousarray(E[u[s:s + 100_000]], dtype="float32"), 1)
        best[s:s + 100_000] = c[:, 0]
    _write_partition(d, Path(a.out), best, {"method": "FAISS IVF cell of the released index",
                                            "index": a.index, "nlist": int(index.nlist)})


def cmd_compare(a: argparse.Namespace) -> None:
    """Pairwise AMI, ARI and nesting over active elements, for partitions given as name=folder
    (each with labels_rows.npy), plus the element's source (authority, OMOP domain)."""
    import duckdb
    import pandas as pd
    from sklearn.metrics import adjusted_mutual_info_score, adjusted_rand_score

    d = Path(a.sel)
    sel = json.loads((d / "select.json").read_text())
    src = duckdb.sql(f"""SELECT CASE WHEN source_authority = 'OMOP'
             THEN 'OMOP:' || coalesce(metadata_variants[1].omop_domain_id, '') ELSE source_authority END AS s
           FROM read_parquet('{sel["bundle"]}/elements.parquet', file_row_number=true)
           ORDER BY file_row_number""").df().s.to_numpy()
    parts = {"source": pd.factorize(src)[0]}
    for kv in a.parts:
        name, folder = kv.split("=", 1)
        parts[name] = np.load(Path(folder) / "labels_rows.npy")
    active = np.load(d / "inverse.npy") >= 0
    parts = {k: v[active] for k, v in parts.items()}

    def nest(p, q):  # share of elements in their p-cluster's majority q-cluster
        return float(pd.crosstab(p, q).max(axis=1).sum() / len(p))

    out, names = [], list(parts)
    for i, x in enumerate(names):
        for y in names[i + 1:]:
            r = {"a": x, "b": y, "clusters_a": len(np.unique(parts[x])), "clusters_b": len(np.unique(parts[y])),
                 "ami": adjusted_mutual_info_score(parts[x], parts[y]),
                 "ari": adjusted_rand_score(parts[x], parts[y]),
                 "a_within_b": nest(parts[x], parts[y]), "b_within_a": nest(parts[y], parts[x])}
            print(json.dumps({k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items()}), flush=True)
            out.append(r)
    pd.DataFrame(out).round(4).to_csv(a.out, index=False)


def cmd_stability(a: argparse.Namespace) -> None:
    """For each cluster of the first partition (the reference), over active elements: its best
    Jaccard match in each other partition, the lowest of those, and its core, the share of it
    in the largest group that every other partition also keeps in one cluster."""
    import pandas as pd

    active = np.load(Path(a.sel) / "inverse.npy") >= 0
    names, labs = [], []
    for kv in a.parts:
        name, folder = kv.split("=", 1)
        names.append(name); labs.append(np.load(Path(folder) / "labels_rows.npy")[active].astype("int64"))
    if len(labs) < 2:
        raise SystemExit("need a reference and at least one other partition")
    ref = labs[0]
    n = pd.Series(ref).value_counts().rename("n")
    out = pd.DataFrame(n)
    for name, o in zip(names[1:], labs[1:]):
        inter = pd.DataFrame({"r": ref, "o": o}).value_counts().rename("i").reset_index()
        inter["nr"] = inter.r.map(n); inter["no"] = inter.o.map(pd.Series(o).value_counts())
        inter["j"] = inter.i / (inter.nr + inter.no - inter.i)
        out[f"jaccard_{name}"] = inter.groupby("r").j.max()
    jcols = [c for c in out if c.startswith("jaccard_")]
    out["min_jaccard"] = out[jcols].min(axis=1)
    _, key = np.unique(np.stack(labs[1:], axis=1), axis=0, return_inverse=True)
    core = pd.DataFrame({"r": ref, "k": key.ravel()}).value_counts().groupby("r").max()
    out["core"] = core / out.n
    out = out.rename_axis("label").reset_index().sort_values("n", ascending=False).round(4)
    out.to_csv(a.out, index=False)
    tot = out.n.sum()
    for t in (0.8, 0.5):
        m = out.min_jaccard >= t
        print(f"{names[0]}: {int(m.sum())} of {len(out)} clusters with min Jaccard >= {t} "
              f"({out.n[m].sum() / tot:.1%} of elements)")
    print(f"{names[0]}: elements in their cluster's core {(out.core * out.n).sum() / tot:.1%}", flush=True)


def cmd_summary(a: argparse.Namespace) -> None:
    """What a fit's clusters hold: sources, OMOP share, the largest and the most mixed
    clusters with sample element names. Written to <fit>/cluster_summary.txt, which
    stays out of git (it quotes OMOP concept names)."""
    import contextlib
    import io

    import duckdb
    import pandas as pd

    sel, fit = Path(a.sel), Path(a.fit)
    b = json.loads((sel / "select.json").read_text())["bundle"]
    lab = np.load(fit / "labels_rows.npy")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        df = duckdb.sql(f"""SELECT file_row_number AS r, source_authority AS auth, item,
            coalesce(metadata_variants[1].omop_domain_id, '') AS dom
            FROM read_parquet('{b}/elements.parquet', file_row_number=true) ORDER BY r""").df()
        if len(df) != len(lab):
            raise SystemExit(f"{len(lab)} labels for {len(df)} release rows")
        df["k"] = lab; df = df[df.k >= 0]
        df["src"] = np.where(df.auth == "OMOP", "OMOP:" + df.dom, df.auth)
        print("elements", len(df), "clusters", df.k.nunique())
        print("\n# authority totals"); print(df.auth.value_counts().to_string())
        g = df.groupby("k")
        size = g.size(); omop = g.apply(lambda x: (x.auth == "OMOP").mean())
        nonomop_auths = g.apply(lambda x: x.loc[x.auth != "OMOP", "auth"].nunique())
        print("\n# cluster size quantiles"); print(size.describe(percentiles=[.1,.5,.9,.99]).round(0).to_string())
        print("\n# clusters by OMOP share")
        bins = pd.cut(omop, [-.001, 0, .5, .9, .999, 1], labels=["no OMOP","<=50%","50-90%","90-99.9%","all OMOP"])
        print(pd.DataFrame({"clusters": bins.value_counts(), "elements": size.groupby(bins).sum()}).sort_index().to_string())
        # where do non-OMOP authorities land
        print("\n# per non-OMOP authority: share of its elements in clusters that also hold OMOP / other authorities")
        d = df.merge(pd.DataFrame({"omop_share": omop, "n_auth": nonomop_auths}), left_on="k", right_index=True)
        for auth, x in d[d.auth != "OMOP"].groupby("auth"):
            print(f"{auth:12s} n={len(x):7d} clusters={x.k.nunique():4d} with_OMOP={np.mean(x.omop_share>0):.2f} with_other_nonOMOP={np.mean(x.n_auth>1):.2f}")
        # dominant source per cluster
        top = g.src.agg(lambda s: s.value_counts().index[0]); purity = g.src.agg(lambda s: s.value_counts(normalize=True).iloc[0])
        print("\n# clusters by dominant source (count, median purity)")
        print(pd.DataFrame({"clusters": top.value_counts(), "median_purity": purity.groupby(top).median().round(2)}).head(20).to_string())
        print("\n# 25 largest clusters")
        for k in size.sort_values(ascending=False).index[:25]:
            x = df[df.k == k]; vc = x.src.value_counts(normalize=True).head(3)
            ex = x.item.drop_duplicates().sample(min(5, x.item.nunique()), random_state=0).str.slice(0, 40).tolist()
            print(f"k={k} n={len(x)} | " + ", ".join(f"{s} {v:.0%}" for s, v in vc.items()) + " | " + " ; ".join(ex))
        print("\n# 15 most mixed clusters (>=200 elements, OMOP 20-80%, >=2 non-OMOP authorities)")
        m = size[(size >= 200) & omop.between(.2, .8) & (nonomop_auths >= 2)].sort_values(ascending=False).index[:15]
        for k in m:
            x = df[df.k == k]; vc = x.src.value_counts(normalize=True).head(4)
            ex = x.groupby("auth").item.first().str.slice(0, 35).to_dict()
            print(f"k={k} n={len(x)} | " + ", ".join(f"{s} {v:.0%}" for s, v in vc.items()) + " | " + " ; ".join(f"{au}: {i}" for au, i in ex.items()))
    (fit / "cluster_summary.txt").write_text(buf.getvalue())
    print(buf.getvalue(), end="")


def cmd_naming_input(a: argparse.Namespace) -> None:
    """A fit in the layout of figure_topics.py's `cluster` output, so that its `phrases`
    step (and the naming that reads phrases.csv) runs unchanged: clusters.parquet
    (row_idx, authority, is_project, collection, cluster 0..K-1) for every active element,
    clusters.csv with each cluster's TF-IDF terms, and label_map.csv (cluster -> fit label)."""
    import sys

    import pandas as pd
    from sklearn.feature_extraction.text import TfidfVectorizer

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from figure3_embedding_summary import load_elements
    from figure_topics import _element_text

    sel, fit, out = Path(a.sel), Path(a.fit), Path(a.out)
    b = Path(json.loads((sel / "select.json").read_text())["bundle"])
    lab = np.load(fit / "labels_rows.npy")
    active = np.flatnonzero(np.load(sel / "inverse.npy") >= 0)
    labels, cl = np.unique(lab[active], return_inverse=True)
    if labels.min() < 0:
        raise SystemExit("an active element has no cluster")
    el = load_elements(b / "elements.parquet").set_index("row_idx").loc[active]
    out.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"row_idx": active, "authority": el["authority"].to_numpy(),
                  "is_project": el["is_project"].to_numpy(), "collection": el["collection"].to_numpy(),
                  "cluster": cl}).to_parquet(out / "clusters.parquet", index=False)
    pd.DataFrame({"cluster": np.arange(len(labels)), "fit_label": labels}).to_csv(out / "label_map.csv", index=False)
    text = _element_text(el).to_numpy()
    # As figure_topics.py `cluster`: one document per cluster, top 10 terms.
    tfidf = TfidfVectorizer(stop_words="english", token_pattern=r"(?u)\b[a-zA-Z][a-zA-Z-]{2,}\b",
                            max_features=30000, sublinear_tf=True)
    M = tfidf.fit_transform([" ".join(text[cl == k]) for k in range(len(labels))])
    vocab = np.array(tfidf.get_feature_names_out())
    rows = [{"cluster": k, "n": int((cl == k).sum()),
             "terms": ", ".join(vocab[np.asarray(M[k].todense()).ravel().argsort()[::-1][:10]])}
            for k in range(len(labels))]
    pd.DataFrame(rows).to_csv(out / "clusters.csv", index=False)
    print(json.dumps({"elements": int(len(active)), "clusters": int(len(labels)), "out": str(out)}), flush=True)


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
    s = sub.add_parser("select")
    s.add_argument("--bundle", required=True, help="release folder with elements.parquet and embeddings.npy")
    s.add_argument("--out", required=True)
    s.add_argument("--omop-cap", type=int, default=100_000, help="OMOP-only unique vectors in the fit set")
    s.add_argument("--seed", type=int, default=0)
    s.set_defaults(func=cmd_select)

    s = sub.add_parser("fit-input")
    s.add_argument("--sel", required=True, help="select's folder, with umap10d.npy from umap-gpu")
    s.set_defaults(func=cmd_fit_input)

    s = sub.add_parser("assign")
    s.add_argument("--sel", required=True)
    s.add_argument("--fit", required=True, help="a dpmm_subclusters.jl output folder (labels.npy, run.json)")
    s.set_defaults(func=cmd_assign)

    s = sub.add_parser("umap-gpu")
    s.add_argument("--data", required=True, help="N×D float matrix (.npy)")
    s.add_argument("--prep-dir", help="prepare's output: use its unique rows and kNN graph")
    s.add_argument("--rows", help="without --prep-dir: .npy of the rows of --data to embed (select's unique_rows)")
    s.add_argument("--out", required=True)
    s.add_argument("--n-neighbors", type=int, default=30, help="without --prep-dir")
    s.set_defaults(func=cmd_umap_gpu)
    s = sub.add_parser("vi", help="truncated variational DP mixture on the same fit set, then every unique vector")
    s.add_argument("--sel", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--k", type=int, default=300, help="truncation")
    s.add_argument("--alpha", type=float, default=1.0)
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--max-iter", type=int, default=300)
    s.set_defaults(func=cmd_vi)

    s = sub.add_parser("ivf-cells", help="each unique vector's cell in the release's FAISS IVF index")
    s.add_argument("--sel", required=True)
    s.add_argument("--index", required=True, help="the release's .faiss file")
    s.add_argument("--out", required=True)
    s.set_defaults(func=cmd_ivf_cells)

    s = sub.add_parser("compare", help="pairwise AMI/ARI/nesting over active elements, plus their source")
    s.add_argument("--sel", required=True)
    s.add_argument("--out", required=True, help="CSV")
    s.add_argument("parts", nargs="+", help="name=folder with labels_rows.npy")
    s.set_defaults(func=cmd_compare)

    s = sub.add_parser("stability", help="per cluster of the first partition: best Jaccard match in the others, core share")
    s.add_argument("--sel", required=True)
    s.add_argument("--out", required=True, help="CSV")
    s.add_argument("parts", nargs="+", help="name=folder with labels_rows.npy; the first is the reference")
    s.set_defaults(func=cmd_stability)

    s = sub.add_parser("summary", help="sources, OMOP share and sample names per cluster of one fit")
    s.add_argument("--sel", required=True)
    s.add_argument("--fit", required=True, help="folder with labels_rows.npy")
    s.set_defaults(func=cmd_summary)

    s = sub.add_parser("naming-input", help="a fit in figure_topics.py's cluster layout, for its phrases step")
    s.add_argument("--sel", required=True)
    s.add_argument("--fit", required=True)
    s.add_argument("--out", required=True)
    s.set_defaults(func=cmd_naming_input)

    s = sub.add_parser("evaluate")
    s.add_argument("--labels", required=True)
    s.add_argument("--other", required=True, help="ground truth or another partition, same row order")
    s.set_defaults(func=cmd_evaluate)
    a = p.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()
