"""Data for the topic map of a full release: every active element at its 2D UMAP
position, coloured by its cluster in one of several partitions (DP-mixture chains,
variational fits, a consensus; topic_bnp.py) or by its source.

The page (scripts/topic_map.html, copied as index.html) draws all points with WebGL
and switches between partitions without reloading the points. It loads element names
only for the point under the cursor or the selected cluster, so the first load is the
binary files and meta.json, not every name.

Output folder:
    index.html            the page
    meta.json             counts, sources, OMOP domains, and one entry per partition with
                          one entry per cluster: size, centre, top sources, OMOP share,
                          sample names, name/theme (if named) and stability (if given)
    xy.u16                x, y per point, quantised to 0..65535 over the bounding box
    part/<id>.u16         cluster index per point, one file per partition
    source.u8             source authority index per point
    domain.u8             OMOP domain index per point (0 = not OMOP)
    names/<j>.json        [item, rop_id] for points j*chunk .. (j+1)*chunk-1

Points are grouped by their cluster in the first partition, in random order within it,
so that partition's clusters read from few name files.

    python scripts/topic_map.py --sel /work/bnp/v2026.12 --out /work/bnp/v2026.12/map \\
        --part s2=/work/bnp/v2026.12/i3000_ps0.1_s2 --names s2=names.csv \\
        --stability s2=stability_dpmm.csv --part vi_s0=/work/bnp/v2026.12/vi_k300_s0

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


def _pairs(items: list[str] | None, what: str) -> dict[str, str]:
    out = {}
    for kv in items or []:
        if "=" not in kv:
            raise SystemExit(f"--{what} wants id=path, got {kv!r}")
        k, v = kv.split("=", 1)
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", k):
            raise SystemExit(f"--{what}: id {k!r} must be letters, digits, '_', '.' or '-'")
        out[k] = v
    return out


def _title(pid: str, run: dict) -> str:
    if "prior_scale" in run:
        return f"DP mixture · scale {run['prior_scale']} · seed {run.get('seed')}"
    if "truncation" in run:
        return f"Variational DP · truncation {run['truncation']} · seed {run.get('seed')}"
    return run.get("title") or pid


def build(sel: Path, out: Path, parts: dict[str, str], names_csv: dict[str, str],
          stab_csv: dict[str, str], max_chars: int, seed: int) -> dict:
    import duckdb

    if not parts:
        raise SystemExit("give at least one --part id=fit_folder")
    for d, what in ((names_csv, "names"), (stab_csv, "stability")):
        unknown = set(d) - set(parts)
        if unknown:
            raise SystemExit(f"--{what} for partitions not given with --part: {sorted(unknown)}")
    s = json.loads((sel / "select.json").read_text())
    inv = np.load(sel / "inverse.npy")
    U = np.load(sel / "umap2d.npy")
    if len(U) != inv.max() + 1:
        raise SystemExit(f"umap2d.npy has {len(U)} rows for {inv.max() + 1} unique vectors")
    el = duckdb.sql(f"""SELECT source_authority AS auth, item, rop_id,
            CASE WHEN source_authority = 'OMOP' THEN coalesce(metadata_variants[1].omop_domain_id, '') END AS dom
          FROM read_parquet('{s["bundle"]}/elements.parquet', file_row_number=true)
          ORDER BY file_row_number""").df()
    if len(el) != len(inv):
        raise SystemExit(f"elements.parquet has {len(el)} rows, inverse.npy {len(inv)}")
    active = np.flatnonzero(inv >= 0)

    labs = {}
    for pid, folder in parts.items():
        lab = np.load(Path(folder) / "labels_rows.npy")
        if len(lab) != len(inv):
            raise SystemExit(f"{pid}: {len(lab)} labels for {len(inv)} release rows")
        if (lab[active] < 0).any():
            raise SystemExit(f"{pid}: an active element has no cluster")
        labs[pid] = lab

    # Points grouped by their cluster in the first partition, random order within it.
    rng = np.random.default_rng(seed)
    first = next(iter(parts))
    _, k0 = np.unique(labs[first][active], return_inverse=True)
    order = np.lexsort((rng.random(len(active)), k0))
    rows = active[order]
    xy = U[inv[rows]].astype("float64")
    lo, hi = xy.min(0), xy.max(0)
    q = np.round((xy - lo) / (hi - lo) * 65535).astype("<u2")

    sources = el.auth.value_counts().index.tolist()          # most elements first
    domains = [""] + sorted(d for d in el.dom.dropna().unique() if d != "")
    src = pd.Categorical(el.auth.to_numpy()[rows], categories=sources).codes.astype("u1")
    dom = pd.Categorical(el.dom.fillna("").to_numpy()[rows], categories=domains).codes.astype("u1")
    omop = sources.index("OMOP") if "OMOP" in sources else -1

    out.mkdir(parents=True, exist_ok=True)
    for sub in ("names", "part"):
        (out / sub).mkdir(exist_ok=True)
        for f in (out / sub).iterdir():
            f.unlink()
    (out / "cluster.u16").unlink(missing_ok=True)            # single-partition layout
    q.tofile(out / "xy.u16")
    src.tofile(out / "source.u8")
    dom.tofile(out / "domain.u8")

    item, rid = el.item.to_numpy(), el.rop_id.to_numpy()
    for j in range(0, len(rows), CHUNK):
        part = [[_text(item[i], max_chars), str(rid[i])] for i in rows[j:j + CHUNK]]
        (out / "names" / f"{j // CHUNK}.json").write_text(json.dumps(part, ensure_ascii=False, separators=(",", ":")))

    # Sample names come from a random subset of each cluster's points.
    shuffled = rng.permutation(len(rows))
    partitions = []
    for pid, folder in parts.items():
        labels, kidx = np.unique(labs[pid][rows], return_inverse=True)
        if len(labels) > 65535:
            raise SystemExit(f"{pid}: {len(labels)} clusters do not fit in uint16")
        kidx.astype("<u2").tofile(out / "part" / f"{pid}.u16")
        K = len(labels)
        n = np.bincount(kidx, minlength=K)
        df = pd.DataFrame({"k": kidx, "x": q[:, 0], "y": q[:, 1], "s": src, "d": dom})
        med = df.groupby("k")[["x", "y"]].median()
        sc = pd.crosstab(df.k, df.s, normalize="index")
        dd = df[df.d > 0]
        dc = pd.crosstab(dd.k, dd.d, normalize="index") if len(dd) else pd.DataFrame()
        samp = (pd.DataFrame({"k": kidx[shuffled], "i": rows[shuffled]})
                .groupby("k").head(40).groupby("k").i.apply(list))
        names = stab = None
        if pid in names_csv:
            names = pd.read_csv(names_csv[pid])
            names = names.set_index("fit_label" if "fit_label" in names.columns else "cluster")
            stale = sorted(set(names.index.astype(int)) - set(labels.tolist()))
            if stale:
                raise SystemExit(f"{pid}: names list clusters the fit does not have: {stale[:10]}")
        if pid in stab_csv:
            stab = pd.read_csv(stab_csv[pid]).set_index("label")
            if set(stab.index) != set(labels.tolist()):
                raise SystemExit(f"{pid}: {stab_csv[pid]} was not computed with this partition first")
        color_order = rng.permutation(K)
        clusters = []
        for k, lab_k in enumerate(labels):
            srow = sc.loc[k].sort_values(ascending=False).head(4)
            drow = dc.loc[k].sort_values(ascending=False).head(3) if k in dc.index else pd.Series(dtype=float)
            uniq = pd.unique(np.array([_text(item[i], 60) for i in samp.get(k, [])], dtype=object))
            c = {"label": int(lab_k), "n": int(n[k]), "cx": float(med.x[k]), "cy": float(med.y[k]),
                 "sources": [[sources[i], round(float(v), 3)] for i, v in srow.items() if v > 0],
                 "omop_domains": [[domains[i], round(float(v), 3)] for i, v in drow.items() if v > 0],
                 "omop_share": round(float(sc.loc[k, omop]), 3) if omop in sc.columns else 0.0,
                 "samples": [t for t in uniq if t][:6],
                 "color": PALETTE[int(color_order[k]) % len(PALETTE)], "name": None, "theme": None}
            if names is not None and lab_k in names.index:
                c["name"] = _text(names.at[lab_k, "name"], 120) or None
                c["theme"] = _text(names.at[lab_k, "theme"], 80) if "theme" in names.columns else None
                if "coherence" in names.columns:
                    c["coherence"] = _text(names.at[lab_k, "coherence"], 20)
            if stab is not None:
                c["stability"] = round(float(stab.at[lab_k, "min_jaccard"]), 3)
                c["core"] = round(float(stab.at[lab_k, "core"]), 3)
            clusters.append(c)
        run_f = Path(folder) / "run.json"
        run = json.loads(run_f.read_text()) if run_f.exists() else {}
        partitions.append({"id": pid, "title": _title(pid, run), "folder": Path(folder).name,
                           "clusters": clusters, "named": names is not None,
                           "stability_vs": [c.removeprefix("jaccard_") for c in stab.columns
                                            if c.startswith("jaccard_")] if stab is not None else []})

    rel = re.search(r"v\d{4}\.\d{2}", Path(s["bundle"]).name)
    meta = {"title": f"RoP {rel.group(0) if rel else Path(s['bundle']).name} topic map",
            "points": int(len(rows)), "chunk": CHUNK, "sources": sources, "domains": domains,
            "bbox": [lo.tolist(), hi.tolist()], "release": Path(s["bundle"]).name, "partitions": partitions}
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")))
    shutil.copy(Path(__file__).with_name("topic_map.html"), out / "index.html")
    return meta


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--sel", required=True, help="topic_bnp.py select folder (select.json, inverse.npy, umap2d.npy)")
    p.add_argument("--out", required=True)
    p.add_argument("--part", action="append", required=True,
                   help="id=fit folder (labels_rows.npy, run.json); repeat; the first sets the point order")
    p.add_argument("--names", action="append", help="id=names.csv (fit_label or cluster, name, theme); repeat")
    p.add_argument("--stability", action="append",
                   help="id=topic_bnp.py stability CSV computed with that partition first; repeat")
    p.add_argument("--max-chars", type=int, default=160)
    p.add_argument("--seed", type=int, default=0)
    a = p.parse_args()
    m = build(Path(a.sel), Path(a.out), _pairs(a.part, "part"), _pairs(a.names, "names"),
              _pairs(a.stability, "stability"), a.max_chars, a.seed)
    size = sum(f.stat().st_size for f in Path(a.out).rglob("*") if f.is_file())
    print(json.dumps({"points": m["points"], "partitions": {x["id"]: len(x["clusters"]) for x in m["partitions"]},
                      "files": sum(1 for _ in Path(a.out).rglob("*")), "megabytes": round(size / 1e6, 1)}))


if __name__ == "__main__":
    main()
