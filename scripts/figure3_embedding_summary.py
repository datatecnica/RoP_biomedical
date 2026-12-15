#!/usr/bin/env python3
"""Figure 3 (Technical Validation) for the Scientific Data manuscript.

Subcommands:

    strata   Count rows per sampling stratum and plan sample sizes.
    check    Checksums against manifest.json, row counts across parquet/npy/
             FAISS, vector norms, re-encoding of sampled rows (catches row
             misalignment and records which search_text recipe was used),
             self-retrieval through the index. Run this before the panels.
    umap     Panel a: UMAP of up to --cap rows per open source authority plus
             all project collection rows.
    nearest  Panel b: exact nearest open-vocabulary element for every project
             collection element.
    cells    Panel c: FAISS inverted-file cells by distinct source authorities.
    recall   Panel d: recall of cross-vocabulary equivalents (shared
             canonical_concept_id, different source authority) at k = 1..64,
             for each --nprobe, plus exact search as a reference.
    plot     Draw Figure 3 (PDF, SVG, PNG) and write figure3_values.json, the
             numbers for the manuscript's [value] placeholders.
    reembed  Comparison runs: re-encode every row with --model (sapbert,
             biolord) and --template (released, clean) into a new data
             directory, then run the steps above with --data-dir on it.

    python scripts/figure3_embedding_summary.py check   --data-dir D --out R
    python scripts/figure3_embedding_summary.py umap    --data-dir D --out R
    python scripts/figure3_embedding_summary.py nearest --data-dir D --out R
    python scripts/figure3_embedding_summary.py cells   --data-dir D --out R
    python scripts/figure3_embedding_summary.py recall  --data-dir D --out R
    python scripts/figure3_embedding_summary.py plot    --results R

D holds elements.parquet, embeddings.npy, embeddings.faiss and manifest.json
from the release. Each step writes <step>.json with its settings, package
versions and summary counts.

Strata
------
One stratum per source_authority, with two refinements:

* OMOP rows are split by vocabulary (metadata ``omop_vocabulary_id``), so
  Athena-LOINC, RxNorm, UCUM… are separate strata instead of one block that
  holds most of the release.
* Project collections (boutique and AMP rows) get one stratum per collection,
  taken from the first entry of ``member_of_collections``.

Synonym columns (for panel d2, synonym → concept recall)
--------------------------------------------------------
* ``n_with_alt_names``   rows with any ``alternate_names``
* ``n_usable_syn``       rows with at least one synonym that is not the item
                         or description after normalisation (lower case,
                         punctuation removed, word order ignored)
* ``n_unambiguous_syn``  rows with at least one usable synonym that no other
                         row uses as its item, description or synonym

Usage
-----
    python scripts/figure3_embedding_summary.py strata \\
        --elements /data/rop/v2026.08/elements.parquet \\
        --out results/figure3

    # quick local smoke test on a random subset (ambiguity counts are then
    # only indicative, since collisions with unsampled rows are missed)
    python scripts/figure3_embedding_summary.py strata \\
        --elements elements.parquet --out /tmp/f3 --sample-rows 50000
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
)
logger = logging.getLogger("figure3")

PROJECT_AUTHORITIES = ("DataTecnica-boutique", "AMP (SysBio FAIRplex)")
METADATA_COLUMNS = ("metadata_", "metadata_variants")
REQUIRED_COLUMNS = ("source_authority", "item", "description", "alternate_names")

# Matches "omop_vocabulary_id": "LOINC" whether the metadata is stored as a
# struct (serialised by to_json) or as a JSON string (quotes escaped once
# more by to_json). The class [^"\\] stops at either kind of closing quote.
VOCAB_REGEX = r'omop_vocabulary_id\\?"\s*:\s*\\?"([^"\\]+)'


def _column_types(con, relation: str) -> dict[str, str]:
    rows = con.execute(f"DESCRIBE {relation}").fetchall()
    return {r[0]: r[1] for r in rows}


def _as_text(col: str, col_type: str) -> str:
    """SQL expression rendering any column type as searchable text."""
    if col_type.upper() == "VARCHAR":
        return f"COALESCE({col}, '')"
    return f"COALESCE(to_json({col})::VARCHAR, '')"


def _first_collection(col_type: str | None) -> str:
    if col_type is None:
        return "NULL"
    if col_type.upper().endswith("[]"):
        return "member_of_collections[1]"
    return "NULLIF(split_part(member_of_collections, '|', 1), '')"


def build_strata_table(con, elements: Path, sample_rows: int | None, seed: int) -> None:
    """Create table ``el`` (row_idx, stratum, item, description, alternate_names).

    row_idx is the row's position in the parquet file, which is also its
    position in embeddings.npy and the FAISS index.
    """
    # Views can't take prepared parameters; the relation API avoids
    # interpolating the path into SQL.
    con.read_parquet(str(elements), file_row_number=True).create_view("raw")
    types = _column_types(con, "raw")
    missing = [c for c in REQUIRED_COLUMNS if c not in types]
    if missing:
        raise SystemExit(f"{elements} lacks required columns: {missing}")

    meta_cols = [c for c in METADATA_COLUMNS if c in types]
    logger.info("Metadata columns found: %s", meta_cols or "none")
    if not meta_cols:
        logger.warning("No metadata column: OMOP rows cannot be split by vocabulary")
    meta_text = " || ' ' || ".join(_as_text(c, types[c]) for c in meta_cols) or "''"
    first_coll = _first_collection(types.get("member_of_collections"))
    project_list = ", ".join(f"'{a}'" for a in PROJECT_AUTHORITIES)

    sample_clause = ""
    if sample_rows:
        sample_clause = f"USING SAMPLE reservoir({int(sample_rows)} ROWS) REPEATABLE ({int(seed)})"
        logger.info("Sampling %d rows (seed %d): ambiguity counts are indicative only",
                    sample_rows, seed)

    con.execute(f"""
        CREATE TABLE el AS
        SELECT
            file_row_number AS row_idx,
            CASE
                WHEN source_authority = 'OMOP' THEN
                    'OMOP/' || COALESCE(NULLIF(regexp_extract({meta_text}, '{VOCAB_REGEX}', 1), ''),
                                        'unknown-vocabulary')
                WHEN source_authority IN ({project_list}) THEN
                    'Project/' || COALESCE({first_coll}, source_authority)
                ELSE COALESCE(source_authority, 'unknown-authority')
            END AS stratum,
            item,
            description,
            alternate_names
        FROM raw
        {sample_clause}
    """)


def count_strata(con) -> list[dict]:
    """Per-stratum counts. Expects table ``el`` from build_strata_table."""
    # Normalised form: lower case, non-alphanumerics → space, tokens sorted.
    # Runs of separators collapse to one space and trim drops the ends, so
    # there are no empty tokens to filter (and no lambda, whose syntax
    # differs across DuckDB versions).
    con.execute("""
        CREATE OR REPLACE MACRO norm(s) AS
            array_to_string(
                list_sort(string_split(
                    trim(regexp_replace(lower(COALESCE(s, '')), '[^a-z0-9]+', ' ', 'g')), ' ')),
                ' ')
    """)
    con.execute("""
        CREATE TABLE syn AS
        SELECT DISTINCT row_idx, norm(s) AS nsyn
        FROM (
            SELECT row_idx, unnest(string_split(alternate_names, '|')) AS s
            FROM el WHERE alternate_names IS NOT NULL AND alternate_names <> ''
        )
    """)
    con.execute("""
        CREATE TABLE usable AS
        SELECT s.row_idx, s.nsyn
        FROM syn s JOIN el e USING (row_idx)
        WHERE s.nsyn <> '' AND s.nsyn <> norm(e.item) AND s.nsyn <> norm(e.description)
    """)
    # Every name string in the release, with how many distinct rows use it.
    con.execute("""
        CREATE TABLE name_owners AS
        SELECT n, COUNT(DISTINCT row_idx) AS n_rows
        FROM (
            SELECT row_idx, norm(item) AS n FROM el
            UNION ALL SELECT row_idx, norm(description) FROM el
            UNION ALL SELECT row_idx, nsyn FROM syn
        )
        WHERE n <> ''
        GROUP BY n
    """)
    rows = con.execute("""
        WITH per_row AS (
            SELECT
                e.row_idx,
                e.stratum,
                (e.alternate_names IS NOT NULL AND e.alternate_names <> '') AS has_alt,
                EXISTS (SELECT 1 FROM usable u WHERE u.row_idx = e.row_idx) AS has_usable,
                EXISTS (
                    SELECT 1 FROM usable u JOIN name_owners o ON o.n = u.nsyn
                    WHERE u.row_idx = e.row_idx AND o.n_rows = 1
                ) AS has_unambiguous
            FROM el e
        )
        SELECT stratum,
               COUNT(*)                                  AS n_rows,
               COUNT(*) FILTER (WHERE has_alt)           AS n_with_alt_names,
               COUNT(*) FILTER (WHERE has_usable)        AS n_usable_syn,
               COUNT(*) FILTER (WHERE has_unambiguous)   AS n_unambiguous_syn
        FROM per_row
        GROUP BY stratum
        ORDER BY n_rows DESC, stratum
    """).fetchall()
    cols = ["stratum", "n_rows", "n_with_alt_names", "n_usable_syn", "n_unambiguous_syn"]
    return [dict(zip(cols, r)) for r in rows]


def plan_allocation(strata: list[dict], target: int, umap_cap: int) -> list[dict]:
    """Add per-panel sample sizes and shares to each stratum (in place)."""
    total = sum(s["n_rows"] for s in strata) or 1
    for s in strata:
        is_project = s["stratum"].startswith("Project/")
        s["share"] = s["n_rows"] / total
        s["umap_n"] = min(s["n_rows"], umap_cap)
        # Project CDEs resemble real Forge queries: use all of them.
        s["d1_n"] = s["n_rows"] if is_project else min(s["n_rows"], target)
        s["d2_n"] = min(s["n_unambiguous_syn"], target)
        s["d2_below_target"] = s["d2_n"] < target
    return strata


def _print_table(strata: list[dict], target: int) -> None:
    try:
        from rich.console import Console
        from rich.table import Table
    except ImportError:
        for s in strata:
            print(s)
        return
    t = Table(title=f"Figure 3 strata (target {target} per stratum)")
    for name, justify in [("stratum", "left"), ("rows", "right"), ("share", "right"),
                          ("alt names", "right"), ("usable syn", "right"),
                          ("unambig. syn", "right"), ("UMAP", "right"),
                          ("d1", "right"), ("d2", "right")]:
        t.add_column(name, justify=justify)
    for s in strata:
        d2 = f"{s['d2_n']:,}" + (" *" if s["d2_below_target"] else "")
        t.add_row(s["stratum"], f"{s['n_rows']:,}", f"{s['share']:.2%}",
                  f"{s['n_with_alt_names']:,}", f"{s['n_usable_syn']:,}",
                  f"{s['n_unambiguous_syn']:,}", f"{s['umap_n']:,}",
                  f"{s['d1_n']:,}", d2)
    # Fixed width: in pod logs there is no terminal and rich would default to 80 columns.
    Console(width=140).print(t)
    print("* fewer usable unambiguous synonyms than the target: take all, report wider CI")


def cmd_strata(args: argparse.Namespace) -> None:
    import duckdb

    elements = Path(args.elements)
    if not elements.exists():
        raise SystemExit(f"Not found: {elements}")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect(":memory:")
    if args.memory_limit:
        con.execute(f"SET memory_limit = '{args.memory_limit}'")
    if args.threads:
        con.execute(f"SET threads = {int(args.threads)}")

    t0 = time.time()
    build_strata_table(con, elements, args.sample_rows, args.seed)
    n = con.execute("SELECT COUNT(*) FROM el").fetchone()[0]
    logger.info("Loaded %d rows in %.1fs", n, time.time() - t0)

    t0 = time.time()
    strata = plan_allocation(count_strata(con), args.target, args.umap_cap)
    logger.info("Counted %d strata in %.1fs", len(strata), time.time() - t0)

    import csv
    csv_path = out / "strata.csv"
    with csv_path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(strata[0].keys()))
        w.writeheader()
        w.writerows(strata)
    json_path = out / "strata.json"
    json_path.write_text(json.dumps({
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "elements": str(elements),
        "elements_bytes": elements.stat().st_size,
        "rows_counted": n,
        "sample_rows": args.sample_rows,
        "seed": args.seed,
        "target_per_stratum": args.target,
        "umap_cap": args.umap_cap,
        "strata": strata,
    }, indent=2))
    logger.info("Wrote %s and %s", csv_path, json_path)
    _print_table(strata, args.target)


# =============================================================================
# Panels a–d: shared helpers
# =============================================================================

MODEL_NAME = "cambridgeltl/SapBERT-from-PubMedBERT-fulltext"
OPEN_LABEL_PROJECT = "Project collections"


def _paths(data_dir: Path) -> dict[str, Path]:
    p = {k: data_dir / f for k, f in [("elements", "elements.parquet"),
                                      ("npy", "embeddings.npy"),
                                      ("faiss", "embeddings.faiss"),
                                      ("manifest", "manifest.json")]}
    for k in ("elements", "npy", "faiss"):
        if not p[k].exists():
            raise SystemExit(f"Missing {p[k]}")
    return p


def _versions() -> dict[str, str]:
    import importlib
    out = {"python": sys.version.split()[0]}
    for m in ("numpy", "faiss", "umap", "duckdb", "pyarrow", "matplotlib", "torch", "transformers"):
        try:
            out[m] = getattr(importlib.import_module(m), "__version__", "?")
        except ImportError:
            continue
    return out


def _write_run(out: Path, step: str, settings: dict, extra: dict | None = None) -> None:
    rec = {"step": step,
           "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "settings": settings, "versions": _versions()}
    if extra:
        rec.update(extra)
    (out / f"{step}.json").write_text(json.dumps(rec, indent=2, default=str))


def load_elements(elements: Path):
    """Row-aligned element table as a pandas DataFrame.

    Columns: row_idx, authority, is_project, collection, item, description,
    source_code, canonical_concept_id, omop_vocabulary, omop_domain.
    row_idx is the parquet row position = row in embeddings.npy = FAISS id.
    """
    import duckdb

    con = duckdb.connect(":memory:")
    con.execute("SET enable_progress_bar = false")
    con.read_parquet(str(elements), file_row_number=True).create_view("raw")
    types = _column_types(con, "raw")
    first_coll = _first_collection(types.get("member_of_collections"))
    meta = ""
    if "metadata_variants" in types and types["metadata_variants"].upper().startswith("STRUCT"):
        meta = (", metadata_variants[1].omop_vocabulary_id AS omop_vocabulary"
                ", metadata_variants[1].omop_domain_id AS omop_domain")
    else:
        meta = ", NULL AS omop_vocabulary, NULL AS omop_domain"
    project_list = ", ".join(f"'{a}'" for a in PROJECT_AUTHORITIES)
    coll_field = "collection" if "collection" in types else "NULL"
    df = con.execute(f"""
        SELECT file_row_number AS row_idx,
               source_authority AS authority,
               source_authority IN ({project_list}) AS is_project,
               CASE WHEN source_authority IN ({project_list}) THEN {first_coll} END AS collection,
               item, description, source_code,
               {coll_field} AS collection_field,
               canonical_concept_id
               {meta}
        FROM raw ORDER BY file_row_number
    """).df()
    if not (df["row_idx"].to_numpy() == range(len(df))).all():
        raise SystemExit("row_idx is not 0..N-1; cannot align with embeddings")
    return df


def _open_npy(path: Path):
    import numpy as np
    return np.load(path, mmap_mode="r")


def _authority_label(a: str) -> str:
    return "AMP" if a.startswith("AMP") else ("Boutique" if a == "DataTecnica-boutique" else a)


# =============================================================================
# check: alignment and integrity
# =============================================================================

def _recipes(row) -> dict[str, str]:
    """Candidate search_text recipes found in the repository's embedding scripts."""
    s = lambda v: v if isinstance(v, str) and v else None  # None/NaN → None
    desc = s(row.description) or s(row.item) or ""
    src = f"{row.authority} {row.source_code}" if s(row.source_code) else str(row.authority)
    coll = s(row.collection_field)
    foundation = " ".join([desc, src] + ([coll] if coll else []))
    return {
        "description_only": desc,  # embed_boutique/amp_incremental.py
        "description_source_collection": foundation,  # generate_embeddings_direct.py
    }


def _encode(texts: list[str], device: str):
    import numpy as np
    import torch
    from transformers import AutoModel, AutoTokenizer

    tok = AutoTokenizer.from_pretrained(MODEL_NAME)
    model = AutoModel.from_pretrained(MODEL_NAME).to(device).eval()
    out = []
    with torch.no_grad():
        for i in range(0, len(texts), 16):
            enc = tok(texts[i:i + 16], padding=True, truncation=True, max_length=512,
                      return_tensors="pt").to(device)
            h = model(**enc).last_hidden_state
            m = enc["attention_mask"].unsqueeze(-1).float()
            v = (h * m).sum(1) / m.sum(1).clamp(min=1e-9)
            out.append(torch.nn.functional.normalize(v, p=2, dim=1).cpu().numpy())
    return np.vstack(out).astype("float32")


def cmd_check(args: argparse.Namespace) -> None:
    import hashlib

    import faiss
    import numpy as np

    paths = _paths(Path(args.data_dir))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    result: dict = {"files": {}}
    ok = True

    # 1. Checksums against the published manifest
    manifest = json.loads(paths["manifest"].read_text()) if paths["manifest"].exists() else {}
    for key, fname in [("elements", "elements.parquet"), ("npy", "embeddings.npy"),
                       ("faiss", "embeddings.faiss")]:
        rec = {"bytes": paths[key].stat().st_size}
        if not args.skip_sha:
            h = hashlib.sha256()
            with paths[key].open("rb") as f:
                for chunk in iter(lambda: f.read(1 << 24), b""):
                    h.update(chunk)
            rec["sha256"] = h.hexdigest()
            expected = manifest.get("files", {}).get(fname, {}).get("sha256")
            rec["matches_manifest"] = (expected == rec["sha256"]) if expected else None
            ok &= rec["matches_manifest"] is not False
        result["files"][fname] = rec
        logger.info("%s: %s", fname, rec)

    # 2. Row counts
    df = load_elements(paths["elements"])
    X = _open_npy(paths["npy"])
    index = faiss.read_index(str(paths["faiss"]))
    counts = {"parquet_rows": len(df), "npy_rows": int(X.shape[0]), "npy_dim": int(X.shape[1]),
              "faiss_ntotal": int(index.ntotal)}
    result["counts"] = counts
    ok &= counts["parquet_rows"] == counts["npy_rows"] == counts["faiss_ntotal"]
    logger.info("Counts: %s", counts)

    # 3. Norms of a random sample
    rng = np.random.default_rng(args.seed)
    sample = np.sort(rng.choice(len(df), size=min(2000, len(df)), replace=False))
    norms = np.linalg.norm(np.asarray(X[sample]), axis=1)
    result["norms"] = {"min": float(norms.min()), "max": float(norms.max())}
    ok &= bool(abs(norms - 1).max() < 1e-3)

    # 4. Re-encode rows and compare with the stored vector (and its neighbours,
    #    so an off-by-one shift shows up as a better match one row away)
    picks: list[int] = []
    for _, grp in df.groupby(df["authority"].map(_authority_label)):
        picks += rng.choice(grp["row_idx"].to_numpy(), size=min(args.per_authority, len(grp)),
                            replace=False).tolist()
    picks += [0, len(df) - 1]
    picks = sorted({int(i) for i in picks})
    rows = df.set_index("row_idx").loc[picks].reset_index()
    recipe_names = list(_recipes(rows.iloc[0]).keys())
    texts = [t for r in rows.itertuples() for t in _recipes(r).values()]
    V = _encode(texts, args.device).reshape(len(picks), len(recipe_names), -1)
    detail = []
    for j, r in enumerate(rows.itertuples()):
        i = r.row_idx
        cos = {name: float(V[j, k] @ X[i]) for k, name in enumerate(recipe_names)}
        best = max(cos, key=cos.get)
        shifted = {d: float(V[j, recipe_names.index(best)] @ X[i + d])
                   for d in (-1, 1) if 0 <= i + d < len(df)}
        detail.append({"row_idx": i, "authority": r.authority, "best_recipe": best,
                       "cosine": cos, "cosine_row_minus1_plus1": shifted})
    best_cos = np.array([max(d["cosine"].values()) for d in detail])
    result["reencode"] = {"rows": len(detail), "min_best_cosine": float(best_cos.min()),
                          "median_best_cosine": float(np.median(best_cos)),
                          "recipe_by_authority": {}, "detail": detail}
    for d in detail:
        result["reencode"]["recipe_by_authority"].setdefault(
            _authority_label(d["authority"]), {}).setdefault(d["best_recipe"], 0)
        result["reencode"]["recipe_by_authority"][_authority_label(d["authority"])][d["best_recipe"]] += 1
    ok &= bool(best_cos.min() > args.min_cosine)
    logger.info("Re-encode: median best cosine %.5f, min %.5f",
                np.median(best_cos), best_cos.min())

    # 5. Self-retrieval through the index
    ivf = faiss.extract_index_ivf(index)
    ivf.nprobe = 10
    q = rng.choice(len(df), size=min(500, len(df)), replace=False)
    _, I = index.search(np.ascontiguousarray(X[np.sort(q)]), 1)
    self_hit = np.mean([I[k, 0] == i or float(X[I[k, 0]] @ X[i]) > 0.9999
                        for k, i in enumerate(np.sort(q))])
    result["self_retrieval_at_1_nprobe10"] = float(self_hit)
    ok &= self_hit > 0.95
    logger.info("Self-retrieval@1 (nprobe 10): %.3f", self_hit)

    result["ok"] = bool(ok)
    _write_run(out, "check", vars(args) | {"func": None}, result)
    logger.info("check %s -> %s", "PASSED" if ok else "FAILED", out / "check.json")
    if not ok:
        raise SystemExit(1)


# =============================================================================
# a: UMAP
# =============================================================================

def cmd_umap(args: argparse.Namespace) -> None:
    import numpy as np
    import pandas as pd
    import umap

    paths = _paths(Path(args.data_dir))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    df = load_elements(paths["elements"])
    X = _open_npy(paths["npy"])
    rng = np.random.default_rng(args.seed)

    picks = []
    for a, grp in df[~df["is_project"]].groupby("authority"):
        idx = grp["row_idx"].to_numpy()
        picks.append(np.sort(rng.choice(idx, size=min(args.cap, len(idx)), replace=False)))
    picks.append(df.loc[df["is_project"], "row_idx"].to_numpy())
    rows = np.sort(np.concatenate(picks))
    logger.info("UMAP on %d rows (cap %d per open authority + all project rows)",
                len(rows), args.cap)

    t0 = time.time()
    reducer = umap.UMAP(n_neighbors=args.n_neighbors, min_dist=args.min_dist,
                        metric="cosine", random_state=args.seed)
    xy = reducer.fit_transform(np.asarray(X[rows]))
    logger.info("UMAP done in %.0fs", time.time() - t0)

    sub = df.set_index("row_idx").loc[rows]
    res = pd.DataFrame({"row_idx": rows, "x": xy[:, 0], "y": xy[:, 1],
                        "authority": sub["authority"].to_numpy(),
                        "is_project": sub["is_project"].to_numpy(),
                        "collection": sub["collection"].to_numpy()})
    res.to_parquet(out / "a_umap.parquet", index=False)
    counts = res.groupby("authority").size().to_dict()
    _write_run(out, "a_umap", vars(args) | {"func": None},
               {"rows": len(res), "rows_per_authority": counts, "seconds": time.time() - t0})
    logger.info("Wrote %s", out / "a_umap.parquet")


# =============================================================================
# b: nearest open-vocabulary element for each project element (exact)
# =============================================================================

def cmd_nearest(args: argparse.Namespace) -> None:
    import numpy as np

    paths = _paths(Path(args.data_dir))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    df = load_elements(paths["elements"])
    X = _open_npy(paths["npy"])
    proj = df.loc[df["is_project"], "row_idx"].to_numpy()
    is_open = ~df["is_project"].to_numpy()
    Q = np.ascontiguousarray(X[proj])
    best = np.full(len(proj), -np.inf, dtype="float32")
    arg = np.full(len(proj), -1, dtype="int64")

    t0 = time.time()
    for s in range(0, X.shape[0], args.chunk):
        e = min(s + args.chunk, X.shape[0])
        mask = is_open[s:e]
        if not mask.any():
            continue
        cols = np.nonzero(mask)[0]
        S = Q @ np.asarray(X[s:e])[cols].T
        j = S.argmax(1)
        v = S[np.arange(len(proj)), j]
        better = v > best
        best[better], arg[better] = v[better], s + cols[j[better]]
        if (s // args.chunk) % 10 == 0:
            logger.info("rows %d/%d (%.0fs)", e, X.shape[0], time.time() - t0)
    logger.info("Exact nearest neighbours in %.0fs", time.time() - t0)

    d = df.set_index("row_idx")
    res = df.loc[df["is_project"], ["row_idx", "authority", "collection", "item"]].copy()
    res["cosine"] = best
    res["nearest_row"] = arg
    res["nearest_authority"] = d.loc[arg, "authority"].to_numpy()
    res["nearest_vocabulary"] = d.loc[arg, "omop_vocabulary"].to_numpy()
    res["nearest_domain"] = d.loc[arg, "omop_domain"].to_numpy()
    res["nearest_item"] = d.loc[arg, "item"].to_numpy()
    res.to_parquet(out / "b_nearest.parquet", index=False)
    _write_run(out, "b_nearest", vars(args) | {"func": None},
               {"queries": len(res), "open_rows": int(is_open.sum()), "seconds": time.time() - t0})
    logger.info("Wrote %s", out / "b_nearest.parquet")


# =============================================================================
# c: IVF cells by number of distinct source authorities
# =============================================================================

def cmd_cells(args: argparse.Namespace) -> None:
    import faiss
    import numpy as np
    import pandas as pd

    paths = _paths(Path(args.data_dir))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    df = load_elements(paths["elements"])
    labels = df["authority"].map(_authority_label).to_numpy()
    is_project = df["is_project"].to_numpy()
    index = faiss.read_index(str(paths["faiss"]))
    ivf = faiss.extract_index_ivf(index)
    inv = ivf.invlists
    recs, seen = [], 0
    for c in range(ivf.nlist):
        n = inv.list_size(c)
        ids = faiss.rev_swig_ptr(inv.get_ids(c), n).copy() if n else np.array([], dtype="int64")
        seen += n
        la = labels[ids]
        op = la[~is_project[ids]]
        vals, cnt = np.unique(la, return_counts=True)
        recs.append({"cell": c, "size": n,
                     "n_authorities_all": len(vals),
                     "n_authorities_open": len(np.unique(op)),
                     "largest_authority": vals[cnt.argmax()] if n else None,
                     "largest_share": float(cnt.max() / n) if n else None})
    res = pd.DataFrame(recs)
    res.to_csv(out / "c_cells.csv", index=False)
    _write_run(out, "c_cells", vars(args) | {"func": None},
               {"nlist": int(ivf.nlist), "ids_seen": seen, "empty_cells": int((res["size"] == 0).sum())})
    logger.info("Wrote %s (%d cells, %d ids)", out / "c_cells.csv", ivf.nlist, seen)


# =============================================================================
# d: recall of cross-vocabulary equivalents (shared canonical concept id,
#    different source authority)
# =============================================================================

def cmd_recall(args: argparse.Namespace) -> None:
    import faiss
    import numpy as np
    import pandas as pd

    paths = _paths(Path(args.data_dir))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    df = load_elements(paths["elements"])
    X = _open_npy(paths["npy"])
    index = faiss.read_index(str(paths["faiss"]))
    ivf = faiss.extract_index_ivf(index)

    c = df.dropna(subset=["canonical_concept_id"])
    multi = c.groupby("canonical_concept_id")["authority"].nunique()
    c = c[c["canonical_concept_id"].isin(multi[multi > 1].index)]
    by_concept = c.groupby("canonical_concept_id")
    truth = {}
    for _, g in by_concept:
        for r in g.itertuples():
            truth[r.row_idx] = set(g.loc[g["authority"] != r.authority, "row_idx"])
    q = np.array(sorted(truth))
    logger.info("Queries: %d elements in %d shared concepts", len(q), len(multi[multi > 1]))
    Q = np.ascontiguousarray(X[q])
    K = args.k

    def recall_curve(I):
        hits = np.zeros((len(q), K), dtype=bool)
        for n, i in enumerate(q):
            ranked = [j for j in I[n] if j != i and j >= 0][:K]
            for r, j in enumerate(ranked):
                if j in truth[i]:
                    hits[n, r:] = True
                    break
        return hits

    rows, per_query = [], {}
    for nprobe in args.nprobe:
        ivf.nprobe = nprobe
        _, I = index.search(Q, K + 1)
        h = recall_curve(I)
        per_query[f"hit_at_k_nprobe{nprobe}"] = h
        rows += [{"method": f"ivf_nprobe{nprobe}", "k": k + 1, "recall": float(h[:, k].mean()),
                  "n_queries": len(q)} for k in range(K)]
    # Exact search as a reference (not in the legend)
    flat = faiss.IndexFlatIP(X.shape[1])
    for s in range(0, X.shape[0], 200_000):
        flat.add(np.ascontiguousarray(X[s:s + 200_000]))
    _, I = flat.search(Q, K + 1)
    h = recall_curve(I)
    rows += [{"method": "exact", "k": k + 1, "recall": float(h[:, k].mean()),
              "n_queries": len(q)} for k in range(K)]

    pd.DataFrame(rows).to_csv(out / "d_recall.csv", index=False)
    qd = df.set_index("row_idx").loc[q, ["authority", "canonical_concept_id", "item"]].reset_index()
    for name, hh in per_query.items():
        qd[name.replace("hit_at_k", "first_hit_rank")] = np.where(hh.any(1), hh.argmax(1) + 1, -1)
    qd.to_parquet(out / "d_queries.parquet", index=False)
    by_auth = {a: int(n) for a, n in qd["authority"].value_counts().items()}
    _write_run(out, "d_recall", vars(args) | {"func": None},
               {"queries": len(q), "concepts": int((multi > 1).sum()), "queries_by_authority": by_auth})
    logger.info("Wrote %s", out / "d_recall.csv")


# =============================================================================
# plot
# =============================================================================

AUTH_COLOURS = {"OMOP": "#0072B2", "PhenX": "#E69F00", "Mondo": "#009E73", "CDISC": "#CC79A7",
                "HPO": "#56B4E9", "NINDS-CDE": "#D55E00", "DICOM": "#A89400", "BIDS": "#8C8C8C",
                "DUO": "#882255"}


def cmd_plot(args: argparse.Namespace) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    import pandas as pd

    res = Path(args.results)
    out = Path(args.out or args.results)
    out.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.size": 7, "axes.titlesize": 8, "axes.labelsize": 7,
                         "xtick.labelsize": 6.5, "ytick.labelsize": 6.5, "legend.fontsize": 6.5,
                         "axes.spines.top": False, "axes.spines.right": False,
                         "pdf.fonttype": 42, "svg.fonttype": "none"})
    fig, axs = plt.subplots(2, 2, figsize=(180 / 25.4, 160 / 25.4))
    values: dict = {}

    # a
    ax = axs[0, 0]
    a = pd.read_parquet(res / "a_umap.parquet")
    for auth, col in AUTH_COLOURS.items():
        s = a[(~a["is_project"]) & (a["authority"] == auth)]
        if len(s):
            ax.scatter(s["x"], s["y"], s=0.6, c=col, alpha=0.35, lw=0, rasterized=True,
                       label=f"{auth} ({len(s):,})")
    p = a[a["is_project"]]
    ax.scatter(p["x"], p["y"], s=1.2, c="black", lw=0, rasterized=True,
               label=f"{OPEN_LABEL_PROJECT} ({len(p):,})")
    ax.set_xticks([]); ax.set_yticks([]); ax.set_xlabel("UMAP 1"); ax.set_ylabel("UMAP 2")
    leg = ax.legend(markerscale=6, frameon=False, ncol=3, loc="upper center",
                    bbox_to_anchor=(0.5, -0.08), columnspacing=0.8, handletextpad=0.2)
    for h in leg.legend_handles:  # legend swatches at full opacity, unlike the points
        h.set_alpha(1)
    ax.set_title("a", loc="left", fontweight="bold")

    # b
    ax = axs[0, 1]
    b = pd.read_parquet(res / "b_nearest.parquet")
    order = b["collection"].value_counts().index.tolist()
    data = [b.loc[b["collection"] == c, "cosine"].to_numpy() for c in order]
    ax.boxplot(data, vert=False, whis=1.5, widths=0.6, flierprops={"markersize": 1.5},
               medianprops={"color": "black"})
    ax.set_yticks(range(1, len(order) + 1), [f"{c} ({len(d):,})" for c, d in zip(order, data)])
    ax.invert_yaxis()
    ax.set_xlabel("Cosine similarity to nearest\nopen-vocabulary element")
    ax.set_title("b", loc="left", fontweight="bold")
    values["b_median_by_collection"] = {c: float(np.median(d)) for c, d in zip(order, data)}
    values["b_median_all"] = float(b["cosine"].median())
    values["b_nearest_authority_share"] = b["nearest_authority"].value_counts(normalize=True).round(4).to_dict()
    values["b_nearest_domain_share"] = b["nearest_domain"].fillna("non-OMOP").value_counts(normalize=True).round(4).to_dict()

    # c
    ax = axs[1, 0]
    c = pd.read_csv(res / "c_cells.csv")
    col = "n_authorities_all" if args.cells_count == "all" else "n_authorities_open"
    hist = c[col].value_counts().sort_index()
    ax.bar(hist.index, hist.values, color="#1f6f8b", width=0.7)
    ax.set_xticks(hist.index)
    ax.set_xlabel("Distinct source authorities in cell")
    ax.set_ylabel(f"Cells (of {len(c):,})")
    ax.set_title("c", loc="left", fontweight="bold")
    values["c_cells_by_n_authorities"] = {int(k): int(v) for k, v in hist.items()}
    values["c_cell_size"] = {"min": int(c["size"].min()), "median": float(c["size"].median()),
                             "max": int(c["size"].max())}

    # d
    ax = axs[1, 1]
    d = pd.read_csv(res / "d_recall.csv")
    for method, ls in [("ivf_nprobe10", "-"), ("ivf_nprobe64", "--")]:
        s = d[d["method"] == method]
        ax.plot(s["k"], s["recall"], ls, color="black", lw=1.2,
                label=f"{method.split('nprobe')[1]} probed cells")
        values[f"d_recall_{method}"] = {int(k): round(float(r), 4) for k, r in
                                        zip(s["k"], s["recall"]) if k in (1, 5, 10, 64)}
    e = d[d["method"] == "exact"]
    values["d_recall_exact"] = {int(k): round(float(r), 4) for k, r in
                                zip(e["k"], e["recall"]) if k in (1, 5, 10, 64)}
    values["d_queries"] = int(d["n_queries"].iloc[0])
    ax.set_xscale("log", base=2)
    ax.set_xticks([1, 2, 4, 8, 16, 32, 64], ["1", "2", "4", "8", "16", "32", "64"])
    ax.set_ylim(0, 1)
    ax.set_xlabel("k (neighbors retrieved)")
    ax.set_ylabel("Fraction retrieved")
    ax.legend(frameon=False, loc="lower right")
    ax.set_title("d", loc="left", fontweight="bold")

    fig.tight_layout()
    for ext in ("pdf", "svg", "png"):
        fig.savefig(out / f"figure3.{ext}", dpi=300 if ext == "png" else None, bbox_inches="tight")
    (out / "figure3_values.json").write_text(json.dumps(values, indent=2))
    logger.info("Wrote figure3.pdf/.svg/.png and figure3_values.json to %s", out)


# =============================================================================
# reembed: comparison runs with another model or search_text template
# =============================================================================

REEMBED_MODELS = {"sapbert": "cambridgeltl/SapBERT-from-PubMedBERT-fulltext",
                  "biolord": "FremyCompany/BioLORD-2023"}


def cmd_reembed(args: argparse.Namespace) -> None:
    """Write a data directory laid out like the release, with new vectors.

    The other steps then run on it unchanged (--data-dir pointing here).
    The index is built in a separate process: on macOS torch and faiss-cpu
    bundle different OpenMP runtimes and segfault when loaded together.
    """
    import os

    import duckdb
    import numpy as np

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from rop.embed import EmbeddingConfig, clean_search_text, encode_texts

    src = Path(args.elements).resolve()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    df = load_elements(src)
    if args.template == "released":
        texts = [_recipes(r)["description_only" if r.is_project else "description_source_collection"]
                 for r in df.itertuples()]
    else:
        syn = duckdb.connect(":memory:").execute(
            f"SELECT alternate_names FROM read_parquet('{src}', file_row_number=true) "
            "ORDER BY file_row_number").df()["alternate_names"].tolist()
        # Project rows get no synonyms: AMP's alternate_names hold the names of the OMOP
        # concepts they were mapped to (all 290 AMP-OMOP pairs), which would leak panel d's
        # answers into the queries. Open vocabularies keep their own ontology synonyms.
        texts = [clean_search_text(r.item, r.description, None if r.is_project else s)
                 for r, s in zip(df.itertuples(), syn)]
    if args.limit:
        texts, df = texts[:args.limit], df.iloc[:args.limit]
    examples = {a: [texts[i] for i in g.sample(min(3, len(g)), random_state=0).index]
                for a, g in df.groupby("authority")}
    for a, ts in examples.items():
        for t in ts:
            logger.info("[%s] %r", _authority_label(a), t[:160])

    cfg = EmbeddingConfig(model_name=REEMBED_MODELS[args.model], batch_size=args.batch, device=args.device)
    npy = out / "embeddings.npy"
    t0 = time.time()
    if args.reuse_embeddings and npy.exists():
        vecs = np.load(npy)
        if len(vecs) != len(texts):
            raise SystemExit(f"{npy} has {len(vecs)} rows, expected {len(texts)}")
        logger.info("Reusing %s", npy)
    else:
        vecs = encode_texts(texts, cfg, log_every=args.log_every)
        np.save(npy, vecs)
    enc_s = time.time() - t0

    import subprocess

    from rop.embed import train_ivf_centroids

    t0 = time.time()
    lists = 4096 if len(vecs) >= 39 * 4096 else max(1, len(vecs) // 39)
    cent = out / "ivf_centroids.npy"
    if args.index_device == "cpu":
        cent.unlink(missing_ok=True)  # FAISS trains the cells itself
    else:
        np.save(cent, train_ivf_centroids(vecs, lists, device=args.index_device, seed=args.seed))
    del vecs
    repo = Path(__file__).resolve().parent.parent
    logger.info("Building IVF%d index (cells trained on %s)", lists, args.index_device)
    # own process: FAISS and torch must not share one (see docstring)
    subprocess.run([sys.executable, "-c",
                    ("import sys, os, numpy as np, faiss; sys.path.insert(0, sys.argv[1]);"
                    "from rop.embed import build_faiss_index;"
                    "v = np.load(sys.argv[2]); c = np.load(sys.argv[5]) if os.path.exists(sys.argv[5]) else None;"
                    "faiss.write_index(build_faiss_index(v, use_ivf=True, ivf_lists=int(sys.argv[3]),"
                    " centroids=c), sys.argv[4])"),
                    str(repo), str(npy), str(lists), str(out / "embeddings.faiss"), str(cent)],
                   check=True)
    vecs = np.load(npy, mmap_mode="r")
    link = out / "elements.parquet"
    if args.limit:  # row prefix: matching parquet keeps row positions aligned
        duckdb.sql(f"COPY (SELECT * EXCLUDE (file_row_number) FROM read_parquet('{src}', file_row_number=true) "
                   f"WHERE file_row_number < {args.limit} ORDER BY file_row_number) TO '{link}' (FORMAT parquet)")
    elif not link.exists():
        os.symlink(src, link)
    _write_run(out, "reembed", vars(args) | {"func": None}, {
        "model": cfg.model_name, "rows": len(vecs), "encode_seconds": round(enc_s, 1),
        "index": f"IVF{lists},Flat inner product", "index_cells_trained_on": args.index_device,
        "index_seconds": round(time.time() - t0, 1),
        "examples": examples})
    logger.info("Wrote %s (encode %.0fs)", out, enc_s)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--data-dir", required=True,
                        help="folder with elements.parquet, embeddings.npy, embeddings.faiss, manifest.json")
        sp.add_argument("--out", required=True, help="output directory")
        sp.add_argument("--seed", type=int, default=20261210)

    s = sub.add_parser("check", help="checksums, row alignment, re-encoding, self-retrieval")
    common(s)
    s.add_argument("--per-authority", type=int, default=3, help="rows re-encoded per authority")
    s.add_argument("--device", default="cpu", help="cpu, mps or cuda")
    s.add_argument("--min-cosine", type=float, default=0.99)
    s.add_argument("--skip-sha", action="store_true")
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("umap", help="panel a")
    common(s)
    s.add_argument("--cap", type=int, default=15000, help="max rows per open source authority")
    s.add_argument("--n-neighbors", type=int, default=15)
    s.add_argument("--min-dist", type=float, default=0.1)
    s.set_defaults(func=cmd_umap)

    s = sub.add_parser("nearest", help="panel b")
    common(s)
    s.add_argument("--chunk", type=int, default=20000)
    s.set_defaults(func=cmd_nearest)

    s = sub.add_parser("cells", help="panel c")
    common(s)
    s.set_defaults(func=cmd_cells)

    s = sub.add_parser("recall", help="panel d")
    common(s)
    s.add_argument("--k", type=int, default=64)
    s.add_argument("--nprobe", type=int, nargs="+", default=[10, 64])
    s.set_defaults(func=cmd_recall)

    s = sub.add_parser("plot", help="draw Figure 3 from the step outputs")
    s.add_argument("--results", required=True, help="directory with the step outputs")
    s.add_argument("--out", default=None)
    s.add_argument("--cells-count", choices=["all", "open"], default="all",
                   help="panel c: count project groups as authorities (all) or not (open)")
    s.set_defaults(func=cmd_plot)

    s = sub.add_parser("reembed", help="re-encode with another model or search_text template")
    s.add_argument("--elements", required=True, help="path to elements.parquet")
    s.add_argument("--out", required=True, help="data directory to write (use as --data-dir afterwards)")
    s.add_argument("--model", choices=sorted(REEMBED_MODELS), required=True)
    s.add_argument("--template", choices=["released", "clean"], required=True,
                   help="released: v2026.08 search_text; clean: rop.embed.clean_search_text "
                        "(synonyms for open vocabularies only)")
    s.add_argument("--device", default="cpu", help="cpu, mps or cuda")
    s.add_argument("--batch", type=int, default=256)
    s.add_argument("--limit", type=int, default=None, help="first N rows only (test)")
    s.add_argument("--log-every", type=int, default=50000,
                   help="log progress every N rows (0: tqdm bar instead)")
    s.add_argument("--index-device", default="cpu",
                   help="where the IVF cells are trained: cpu (FAISS k-means) or a torch device "
                        "such as cuda or mps (rop.embed.train_ivf_centroids)")
    s.add_argument("--reuse-embeddings", action="store_true",
                   help="skip encoding if embeddings.npy exists in --out (rebuild the index only)")
    s.add_argument("--seed", type=int, default=1234, help="k-means sampling seed")
    s.set_defaults(func=cmd_reembed)

    s = sub.add_parser("strata", help="count rows per stratum and plan sample sizes")
    s.add_argument("--elements", required=True, help="path to elements.parquet")
    s.add_argument("--out", required=True, help="output directory")
    s.add_argument("--target", type=int, default=1000,
                   help="queries per stratum for panels d1/d2 (default 1000: ±2 pt CI at recall≈0.9)")
    s.add_argument("--umap-cap", type=int, default=5000,
                   help="max rows per stratum if panel a is subsampled (default 5000)")
    s.add_argument("--sample-rows", type=int, default=None,
                   help="random subset for a local smoke test")
    s.add_argument("--seed", type=int, default=20261210)
    s.add_argument("--memory-limit", default=None, help="DuckDB memory limit, e.g. 12GB")
    s.add_argument("--threads", type=int, default=None)
    s.set_defaults(func=cmd_strata)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
