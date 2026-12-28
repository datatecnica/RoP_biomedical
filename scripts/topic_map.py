"""Data for the topic map of a full release: every active element at its 2D UMAP
position, coloured by its DP-mixture cluster (topic_bnp.py) or by its source.

The page (scripts/topic_map.html, copied as index.html) draws all points with WebGL
and loads element names only for the cluster under the cursor or selected, so the
first load is the binary files and meta.json (~12 MB), not every name.

Output folder:
    index.html            the page
    meta.json             counts, sources, OMOP domains, and one entry per cluster:
                          start and count in point order, centre, top sources, OMOP
                          share, sample names, and name/theme when names.csv is given
    xy.u16                x, y per point, quantised to 0..65535 over the bounding box
    cluster.u16           cluster index per point (0..K-1, points grouped by cluster)
    source.u8             source authority index per point
    domain.u8             OMOP domain index per point (0 = not OMOP)
    names/<k>_<j>.json    [item, rop_id] for points start+j*chunk .. of cluster k

    python scripts/topic_map.py --sel /work/bnp/v2026.12 \\
        --fit /work/bnp/v2026.12/i3000_ps0.1_s2 --out /work/bnp/v2026.12/map

Serve the folder over HTTP (python -m http.server); browsers block fetch() from file://.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path

import numpy as np
import pandas as pd

CHUNK = 20_000
PALETTE = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f",
           "#bcbd22", "#17becf", "#aec7e8", "#ffbb78", "#98df8a", "#ff9896", "#c5b0d5", "#c49c94",
           "#f7b6d2", "#c7c7c7", "#dbdb8d", "#9edae5"]


def _text(v, n: int) -> str:
    return v.replace("\n", " ").strip()[:n] if isinstance(v, str) else ""


def build(sel: Path, fit: Path, out: Path, names_csv: Path | None, max_chars: int, seed: int) -> dict:
    import duckdb

    s = json.loads((sel / "select.json").read_text())
    inv = np.load(sel / "inverse.npy")
    U = np.load(sel / "umap2d.npy")
    lab = np.load(fit / "labels_rows.npy")
    if len(lab) != len(inv):
        raise SystemExit(f"{len(lab)} labels for {len(inv)} release rows")
    if len(U) != inv.max() + 1:
        raise SystemExit(f"umap2d.npy has {len(U)} rows for {inv.max() + 1} unique vectors")
    el = duckdb.sql(f"""SELECT source_authority AS auth, item, rop_id,
            CASE WHEN source_authority = 'OMOP' THEN coalesce(metadata_variants[1].omop_domain_id, '') END AS dom
          FROM read_parquet('{s["bundle"]}/elements.parquet', file_row_number=true)
          ORDER BY file_row_number""").df()
    if len(el) != len(inv):
        raise SystemExit(f"elements.parquet has {len(el)} rows, inverse.npy {len(inv)}")
    active = np.flatnonzero(inv >= 0)
    if (lab[active] < 0).any():
        raise SystemExit("an active element has no cluster")

    # Points grouped by cluster, in random order within a cluster.
    rng = np.random.default_rng(seed)
    labels, kidx = np.unique(lab[active], return_inverse=True)
    order = np.lexsort((rng.random(len(active)), kidx))
    rows, kidx = active[order], kidx[order]
    xy = U[inv[rows]].astype("float64")
    lo, hi = xy.min(0), xy.max(0)
    q = np.round((xy - lo) / (hi - lo) * 65535).astype("<u2")

    sources = el.auth.value_counts().index.tolist()          # most elements first
    domains = [""] + sorted(d for d in el.dom.dropna().unique() if d != "")
    src = pd.Categorical(el.auth.to_numpy()[rows], categories=sources).codes.astype("u1")
    dom = pd.Categorical(el.dom.fillna("").to_numpy()[rows], categories=domains).codes.astype("u1")

    names = None
    if names_csv:
        names = pd.read_csv(names_csv).set_index("cluster")
        stale = sorted(set(names.index.astype(int)) - set(labels.tolist()))
        if stale:
            raise SystemExit(f"names.csv lists clusters the fit does not have: {stale[:10]}")

    out.mkdir(parents=True, exist_ok=True)
    (out / "names").mkdir(exist_ok=True)
    for f in (out / "names").glob("*.json"):
        f.unlink()
    q.tofile(out / "xy.u16")
    kidx.astype("<u2").tofile(out / "cluster.u16")
    src.tofile(out / "source.u8")
    dom.tofile(out / "domain.u8")

    item, rid = el.item.to_numpy(), el.rop_id.to_numpy()
    starts = np.searchsorted(kidx, np.arange(len(labels)))
    color_order = rng.permutation(len(labels))
    clusters = []
    for k, lab_k in enumerate(labels):
        a, b = int(starts[k]), int(starts[k + 1]) if k + 1 < len(labels) else len(rows)
        r = rows[a:b]
        for j in range(0, b - a, CHUNK):
            part = [[_text(item[i], max_chars), str(rid[i])] for i in r[j:j + CHUNK]]
            (out / "names" / f"{k}_{j // CHUNK}.json").write_text(json.dumps(part, ensure_ascii=False,
                                                                            separators=(",", ":")))
        sc = pd.Series(src[a:b]).value_counts(normalize=True).head(4)
        dc = pd.Series(dom[a:b][dom[a:b] > 0]).value_counts(normalize=True).head(3)
        uniq = pd.unique(np.array([_text(item[i], 60) for i in r[:400]], dtype=object))
        entry = {"label": int(lab_k), "start": a, "n": b - a,
                 "cx": float(np.median(q[a:b, 0])), "cy": float(np.median(q[a:b, 1])),
                 "sources": [[sources[i], round(float(v), 3)] for i, v in sc.items()],
                 "omop_domains": [[domains[i], round(float(v), 3)] for i, v in dc.items()],
                 "omop_share": round(float((src[a:b] == sources.index("OMOP")).mean()), 3)
                 if "OMOP" in sources else 0.0,
                 "samples": [t for t in uniq if t][:6],
                 "color": PALETTE[int(color_order[k]) % len(PALETTE)], "name": None, "theme": None}
        if names is not None and lab_k in names.index:
            entry["name"] = _text(names.at[lab_k, "name"], 120) or None
            entry["theme"] = _text(names.at[lab_k, "theme"], 80) if "theme" in names.columns else None
        clusters.append(entry)

    run = json.loads((fit / "run.json").read_text())
    rel = re.search(r"v\d{4}\.\d{2}", Path(s["bundle"]).name)
    meta = {"title": f"RoP {rel.group(0) if rel else Path(s['bundle']).name} topic map",
            "points": int(len(rows)), "clusters": clusters, "chunk": CHUNK,
            "sources": sources, "domains": domains, "bbox": [lo.tolist(), hi.tolist()],
            "fit": {k: run.get(k) for k in ("prior_scale", "alpha", "seed", "iters", "package")},
            "fit_folder": fit.name, "release": Path(s["bundle"]).name,
            "named": names is not None}
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")))
    shutil.copy(Path(__file__).with_name("topic_map.html"), out / "index.html")
    return meta


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--sel", required=True, help="topic_bnp.py select folder (select.json, inverse.npy, umap2d.npy)")
    p.add_argument("--fit", required=True, help="a fit folder with labels_rows.npy and run.json")
    p.add_argument("--out", required=True)
    p.add_argument("--names", help="optional names.csv: cluster (fit label), name, theme")
    p.add_argument("--max-chars", type=int, default=160)
    p.add_argument("--seed", type=int, default=0)
    a = p.parse_args()
    m = build(Path(a.sel), Path(a.fit), Path(a.out), Path(a.names) if a.names else None, a.max_chars, a.seed)
    size = sum(f.stat().st_size for f in Path(a.out).rglob("*") if f.is_file())
    print(json.dumps({"points": m["points"], "clusters": len(m["clusters"]), "named": m["named"],
                      "files": sum(1 for _ in Path(a.out).rglob("*")), "megabytes": round(size / 1e6, 1)}))


if __name__ == "__main__":
    main()
