#!/usr/bin/env python3
"""Build a RoP release, stage by stage, with one verbose log per run.

Stages follow Figure 1 of the Data Descriptor:

  inputs     record every input file (size, SHA-256) and cloned repo commit
  download   fetch the open sources that need no login (HPO, Mondo, DUO,
             BIDS, CDISC, PhenX)
  raw        snapshot each source as published (rop/raw.py): tables in
             data/raw/<source>/<sha16>/, recorded in raw_snapshots.json
  normalize  each open source from its raw snapshot to the common schema
             (rop/normalize/<source>.py -> staging/<source>.parquet),
             counting every dropped row and every changed value
  loinc6     LOINC six-axis fields from Athena relationships
  edges      cross-vocabulary edges from parser xrefs (rop.equivalence)
  dedup      one element per authority and code, links, canonical concept
             (sprint1_dedup_pass1.py)
  boutique   project collections from the boutique raw snapshot: rows of
             the combined file go to each programme named in their Source
             column; one element per (collection, item), a project's own
             file winning over the combined file (rop/normalize/boutique.py)
  carryover  rows carried over unchanged from v2026.08: AMP (its input file
             is not available) and any source in CARRY_OVER_IF_MISSING that
             could not be parsed (DUO: the repository ships only OWL)
  merge      foundation + collections + AMP (the two merge scripts)
  deprecated elements of the previous release that are gone, kept as
             deprecated rows with the reason and replacement read from the raw
             layer (rop/deprecations.py; GOVERNANCE.md §4.2)
  relationships  relationships as each source states them (verbatim)
  validate   element validation (rop.validate) over the combined table
  profile    data-quality checks and comparison with v2026.08

  The embed, index and package stages run on the GPU machine
  (build_release_gpu.py) from the elements.parquet this script writes.

Logs go to logs/<version>/<run_id>/: build.log (DEBUG, every module and
subprocess, millisecond timestamps, file:line), findings.jsonl and
summary.json. Staged parquets and inputs.json go to runs/<version>/<run_id>/.

Usage:
    python scripts/build_release.py --version 2026.12 [--run-id ID]
        [--stages inputs,download,...] [--resume]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import platform
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from rop import runlog  # noqa: E402
from rop.runlog import finding, stage  # noqa: E402

log = logging.getLogger("build_release")

STAGES = ["inputs", "download", "raw", "normalize", "loinc6", "edges", "dedup",
          "boutique", "carryover", "merge", "deprecated", "relationships", "validate", "profile"]
RAW_SOURCES = ["athena", "hpo", "mondo", "duo", "dicom", "bids", "cdisc", "phenx", "ninds_cde",
               "boutique", "hp_umls"]
OPEN_SOURCES = ["athena", "hpo", "mondo", "duo", "dicom", "bids", "cdisc", "phenx", "ninds_cde"]
AUTO_DOWNLOAD = ["hpo", "mondo", "duo", "bids", "cdisc", "phenx", "hp_umls"]
# hp_umls: Monarch's HP <-> UMLS mapping set (rop/ingest/hp_umls.py). Raw layer only:
# no elements, no RoP relationships (UMLS is not in RoP), not in the bundle.
# Athena vocabularies kept even though not standard (decided 2026-12-16).
NONSTANDARD_VOCABS = {"NAACCR"}
# Combined project file; its Source tags -> collections live in rop/normalize/boutique.py.
COMBINED_FILE = "CARD_and_PathND_cdes.csv"
AMP_AUTHORITY = "AMP (SysBio FAIRplex)"
# Open sources that may be carried over from the previous release when their
# parser cannot read the current download (parser name -> source_authority).
# DUO: github.com/EBISPOT/DUO ships only OWL since 2022 and the parser reads OBO.
CARRY_OVER_IF_MISSING = {"duo": "DUO"}
PY = sys.executable


def sha256(path: Path, block: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(block):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- stages

def st_inputs(a, rd: Path, rec: dict) -> None:
    """Record every input: files under data/sources (size, SHA-256), git commits."""
    out = {"recorded_at": datetime.now(timezone.utc).isoformat(), "sources": {}}
    for d in sorted(p for p in a.sources_dir.iterdir() if p.is_dir()):
        entry: dict = {}
        git = d / ".git"
        repos = [d] if git.exists() else [p.parent for p in d.glob("*/.git")]
        if repos:
            entry["git"] = {}
            for r in repos:
                try:
                    rev = subprocess.run(["git", "-C", str(r), "rev-parse", "HEAD"],
                                         capture_output=True, text=True, check=True).stdout.strip()
                    date = subprocess.run(["git", "-C", str(r), "log", "-1", "--format=%cI"],
                                          capture_output=True, text=True).stdout.strip()
                    entry["git"][str(r.relative_to(a.sources_dir))] = {"commit": rev, "date": date}
                except subprocess.CalledProcessError as exc:
                    finding("inputs", "git", "warn", f"cannot read commit of {r}", error=str(exc))
        files = [f for f in d.rglob("*") if f.is_file() and ".git" not in f.parts]
        if not repos:
            entry["files"] = {}
            for f in sorted(files):
                entry["files"][str(f.relative_to(a.sources_dir))] = {
                    "bytes": f.stat().st_size, "sha256": sha256(f)}
        else:
            entry["n_files"] = len(files)
        out["sources"][d.name] = entry
        log.info("input %-16s %s", d.name,
                 f"git {list(entry.get('git', {}).values())}" if repos else f"{len(entry['files'])} files")
    try:
        import pydicom
        out["pydicom_version"] = pydicom.__version__
    except ImportError:
        finding("inputs", "pydicom", "error", "pydicom not installed: DICOM cannot be ingested")
    (rd / "inputs.json").write_text(json.dumps(out, indent=2))
    rec["sources"] = list(out["sources"])


def st_raw(a, rd: Path, rec: dict) -> None:
    """Raw layer (rop/raw.py): each source as published, one snapshot per input
    checksum under --raw-dir, shared between runs. The run records which
    snapshot of each source it used in raw_snapshots.json."""
    from rop.raw import write_snapshot
    snaps = {}
    for src in RAW_SOURCES:
        try:
            d = write_snapshot(src, a.sources_dir, a.raw_dir)
        except FileNotFoundError as exc:
            if src not in CARRY_OVER_IF_MISSING:
                raise
            # No snapshot: the normalize stage then flags the source for carry-over.
            finding("raw", src, "warn", "source files not found; will carry over from previous release",
                    error=str(exc))
            continue
        m = json.loads((d / "raw_manifest.json").read_text())
        snaps[src] = {"dir": str(d), "snapshot": m["snapshot"],
                      "tables": {k: v["rows"] for k, v in m["tables"].items()}}
        log.info("raw %-10s snapshot %s %s", src, m["snapshot"], snaps[src]["tables"])
    (rd / "raw_snapshots.json").write_text(json.dumps(snaps, indent=2))
    rec["snapshots"] = {k: v["snapshot"] for k, v in snaps.items()}


def st_relationships(a, rd: Path, rec: dict) -> None:
    """Relationships between RoP elements, verbatim from each source
    (rop/normalize/relationships.py), from the raw layer."""
    from rop.normalize.relationships import build
    snaps = json.loads((rd / "raw_snapshots.json").read_text())
    rep = build(rd / "elements.parquet", {k: Path(v["dir"]) for k, v in snaps.items()},
                rd / "relationships.parquet")
    for k, v in rep.items():
        log.info("relationships %s: %s", k, v)
    if rep["dangling"]:
        finding("relationships", "dangling", "error", f"{rep['dangling']} relationships point outside RoP")
    for k in ("hpo_unresolved", "mondo_unresolved", "hp_umls_unresolved"):
        if rep.get(k):
            finding("relationships", k, "info", "published relationships whose target is not a RoP element "
                    "(kept in the raw layer only)", counts=rep[k])
    rec.update(rows=rep["rows"], by_source_relationship=rep["by_source_relationship"],
               sha256=sha256(rd / "relationships.parquet"))


def st_download(a, rd: Path, rec: dict) -> None:
    from rop.ingest import SOURCES
    results = {}
    import importlib
    for name in AUTO_DOWNLOAD:
        mod = SOURCES[name] if name in SOURCES else importlib.import_module(f"rop.ingest.{name}")
        fn = getattr(mod, f"download_{name}")
        t0 = time.time()
        try:
            r = fn(a.sources_dir)
            results[name] = {"ok": True, "cached": getattr(r, "cached", None),
                             "bytes": getattr(r, "bytes_downloaded", None),
                             "seconds": round(time.time() - t0, 1)}
            log.info("download %s: %s", name, results[name])
        except Exception as exc:
            results[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            log.exception("download %s failed", name)
            finding("download", name, "error", "download failed", error=str(exc))
    rec["downloads"] = results
    if not all(r["ok"] for r in results.values()):
        raise RuntimeError(f"downloads failed: {[k for k, v in results.items() if not v['ok']]}")
    # Re-record inputs now that the clones exist.
    st_inputs(a, rd, {})


def _normalize_fn(name: str, a, rd: Path):
    """Elements of one open source, normalized from its raw snapshot (rop/normalize/<source>.py)."""
    import importlib
    snaps = json.loads((rd / "raw_snapshots.json").read_text())
    if name not in snaps:  # the raw stage found no files (CARRY_OVER_IF_MISSING sources)
        raise FileNotFoundError(f"no raw snapshot of {name} in this run")
    raw_dir = Path(snaps[name]["dir"])
    mod = importlib.import_module(f"rop.normalize.{name}")
    kw = {"nonstandard_vocabs": NONSTANDARD_VOCABS} if name == "athena" else {}
    log.info("normalize %s from raw snapshot %s", name, snaps[name]["snapshot"])
    return lambda: mod.normalize(raw_dir, **kw)


def st_normalize(a, rd: Path, rec: dict) -> None:
    """Open-source elements from the raw layer: one staging table per source."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    staging = rd / "staging"
    staging.mkdir(exist_ok=True)
    counts = {}
    for name in OPEN_SOURCES:
        out = staging / f"{name}.parquet"
        if a.resume and out.exists():
            counts[name] = pq.read_metadata(out).num_rows
            log.info("normalize %s: exists (%d rows), skipped", name, counts[name])
            continue
        log.info("normalize %s -> %s", name, out)
        t0 = time.time()
        before_skips = dict(runlog.SKIP_COUNTS)
        tables, chunk, n = [], [], 0
        try:
            elements = list(_normalize_fn(name, a, rd)()) if name in CARRY_OVER_IF_MISSING else _normalize_fn(name, a, rd)()
        except FileNotFoundError as exc:
            if name not in CARRY_OVER_IF_MISSING:
                raise
            finding("normalize", name, "warn", "cannot parse current download; will carry over from "
                    "previous release", error=str(exc))
            (rd / "staging_collections").mkdir(exist_ok=True)
            (rd / "staging_collections" / f"carry_{name}.flag").write_text(str(exc))
            continue
        for elem in elements:
            chunk.append(elem.model_dump(mode="json"))
            n += 1
            if len(chunk) == 200_000:
                tables.append(pa.Table.from_pylist(chunk))
                chunk = []
                log.info("  %s: %d rows so far (%.0fs)", name, n, time.time() - t0)
        if chunk:
            tables.append(pa.Table.from_pylist(chunk))
        if not tables:
            finding("normalize", name, "error", "source produced no rows")
            raise RuntimeError(f"{name}: no rows")
        table = pa.concat_tables(tables, promote_options="default")
        pq.write_table(table, out)
        # A carry-over flag left by an earlier failed run of this run-id no longer applies.
        (rd / "staging_collections" / f"carry_{name}.flag").unlink(missing_ok=True)
        skips = {f"{s}:{r}": c - before_skips.get((s, r), 0)
                 for (s, r), c in runlog.SKIP_COUNTS.items() if c - before_skips.get((s, r), 0)}
        counts[name] = n
        log.info("normalize %s: %d rows in %.1fs; skipped %s", name, n, time.time() - t0, skips or "none")
        rec.setdefault("skips", {})[name] = skips
    rec["rows"] = counts
    rec["events"] = {f"{w}:{e}": c for (w, e), c in runlog.EVENT_COUNTS.items()}
    for (w, e), c in runlog.EVENT_COUNTS.items():
        finding("normalize", e, "warn", f"{c} values changed by {w}", where=w, count=c)


def st_loinc6(a, rd: Path, rec: dict) -> None:
    out = rd / "staging" / "loinc_six_axis.parquet"
    runlog.run_logged([PY, str(REPO / "scripts/enrich_athena_loinc_six_axis.py"),
                       "--athena-dir", str(a.sources_dir / "athena"), "--out", str(out)],
                      "enrich_athena_loinc_six_axis", cwd=REPO)
    rec["output"] = str(out)


def st_edges(a, rd: Path, rec: dict) -> None:
    from rop.equivalence import harvest_all, write_edges_parquet
    staging = rd / "staging"
    n = write_edges_parquet(harvest_all(staging), staging / "equivalence_edges.parquet")
    log.info("equivalence edges written: %d", n)
    rec["edges"] = n
    if n == 0:
        finding("edges", "count", "error", "no cross-vocabulary edges harvested")


def st_dedup(a, rd: Path, rec: dict) -> None:
    staging = rd / "staging"
    runlog.run_logged([PY, str(REPO / "scripts/sprint1_dedup_pass1.py"),
                       "--staging-dir", str(staging), "--out", str(staging / "dedup_pass1.parquet"),
                       "--athena-dir", str(a.sources_dir / "athena")],
                      "sprint1_dedup_pass1", cwd=REPO)
    import pyarrow.parquet as pq
    rec["rows"] = pq.read_metadata(staging / "dedup_pass1.parquet").num_rows


def st_boutique(a, rd: Path, rec: dict) -> None:
    """Project collections, normalized from the boutique raw snapshot (rop/normalize/boutique.py)."""
    sys.path.insert(0, str(REPO / "scripts"))
    from ingest_boutique_cdes import write_parquet
    from rop.normalize import boutique
    snap = json.loads((rd / "raw_snapshots.json").read_text())["boutique"]
    raw_dir = Path(snap["dir"])
    log.info("normalize boutique from raw snapshot %s", snap["snapshot"])
    by_collection, unknown, overlaps = boutique.collections(raw_dir)
    tables = json.loads((raw_dir / "raw_manifest.json").read_text())["tables"]
    # An empty or partial boutique input would deprecate every project element it lacks.
    if not tables:
        raise RuntimeError(f"no boutique tables in raw snapshot {raw_dir}")
    if boutique.COMBINED_TABLE not in tables:
        raise RuntimeError(f"{COMBINED_FILE} missing from the boutique input")
    if unknown:
        finding("boutique", "source_tags", "warn", "Source tags with no collection", tags=sorted(unknown))
    for coll, items in sorted(overlaps.items()):
        finding("boutique", coll, "warn", f"{len(items)} items in both the project file and {COMBINED_FILE}; "
                "the project file's rows are used", examples=items[:20])
    rec["split"] = {coll: len(rows) for coll, rows in sorted(by_collection.items())}
    rec["overlaps"] = {coll: len(items) for coll, items in overlaps.items()}
    log.info("boutique rows per collection: %s", rec["split"])
    elements = list(boutique.normalize(raw_dir))
    out = rd / "staging_collections" / "boutique_cdes.parquet"
    out.parent.mkdir(exist_ok=True)
    write_parquet(elements, out)
    rec["rows"] = len(elements)
    log.info("boutique: %d rows -> %s", len(elements), out)


def st_carryover(a, rd: Path, rec: dict) -> None:
    import duckdb
    coll = rd / "staging_collections"
    coll.mkdir(exist_ok=True)
    out = coll / "carryover.parquet"
    prev = a.previous_elements
    # A source is carried over only when its flag is set and it was not normalized in this run.
    authorities = [AMP_AUTHORITY] + [auth for name, auth in CARRY_OVER_IF_MISSING.items()
                                     if (coll / f"carry_{name}.flag").exists()
                                     and not (rd / "staging" / f"{name}.parquet").exists()]
    con = duckdb.connect()
    # Only rows active in the previous release are carried over; its deprecated rows are
    # handled by the `deprecated` stage.
    prev_cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{prev}')").fetchall()]
    active_only = " AND coalesce(is_active, true)" if "is_active" in prev_cols else ""
    drop = [c for c in ("is_active", "replaced_by_rop_id") if c in prev_cols]  # set again by `deprecated`
    exclude = f"EXCLUDE ({', '.join(drop)}) " if drop else ""
    # Carried-over rows are brought to the element schema: v2026.08 wrote AMP with
    # curation_status 'reviewed' (not a CurationStatus) and NULL alternate_codes.
    con.execute(f"COPY (SELECT * {exclude}REPLACE ("
                f"CASE WHEN curation_status = 'reviewed' THEN 'expert-curated' ELSE curation_status END "
                f"AS curation_status, "
                f"COALESCE(alternate_codes, []::STRUCT(vocabulary VARCHAR, code VARCHAR)[]) AS alternate_codes, "
                f"COALESCE(cardinality, 'single') AS cardinality) "
                f"FROM read_parquet('{prev}') WHERE source_authority IN "
                f"({', '.join('?' for _ in authorities)}){active_only}) TO '{out}' (FORMAT PARQUET)", authorities)
    log.info("carried-over rows: curation_status 'reviewed' -> 'expert-curated', "
             "NULL alternate_codes -> [], NULL cardinality -> 'single'")
    counts = dict(con.execute(f"SELECT source_authority, count(*) FROM read_parquet('{out}') "
                              "GROUP BY 1").fetchall())
    log.info("carried over from %s (sha256 %s): %s", prev, sha256(prev)[:16], counts)
    for auth in authorities:
        finding("carryover", auth, "warn" if auth != AMP_AUTHORITY else "info",
                f"{auth} not re-ingested; {counts.get(auth, 0)} rows copied from previous release",
                source=str(prev))
        if not counts.get(auth):
            raise RuntimeError(f"no {auth} rows in {prev}")
    rec["rows"] = counts


def st_merge(a, rd: Path, rec: dict) -> None:
    staging, coll = rd / "staging", rd / "staging_collections"
    mid = coll / "foundation_plus_boutique.parquet"
    runlog.run_logged([PY, str(REPO / "scripts/merge_boutique_with_foundation.py"),
                       "--foundation", str(staging / "dedup_pass1.parquet"),
                       "--boutique", str(coll / "boutique_cdes.parquet"), "--output", str(mid)],
                      "merge_boutique_with_foundation", cwd=REPO)
    final = rd / "elements.parquet"
    runlog.run_logged([PY, str(REPO / "scripts/merge_amp_with_foundation.py"),
                       "--existing", str(mid), "--amp", str(coll / "carryover.parquet"),
                       "--output", str(final)], "merge_amp_with_foundation", cwd=REPO)
    # rop_id from the source accession (rop/identifiers.py), for every row.
    import duckdb
    from rop.identifiers import ROP_ID_SQL
    tmp = final.with_suffix(".tmp.parquet")
    con = duckdb.connect()
    cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{final}')").fetchall()]
    keep = "* EXCLUDE (rop_id)" if "rop_id" in cols else "*"
    con.execute(f"COPY (SELECT {keep}, {ROP_ID_SQL} AS rop_id FROM read_parquet('{final}')) "
                f"TO '{tmp}' (FORMAT PARQUET)")
    tmp.replace(final)
    n, ids, missing = con.execute(f"SELECT count(*), count(DISTINCT rop_id), count(*) - count(rop_id) "
                                  f"FROM read_parquet('{final}')").fetchone()
    log.info("rop_id: %d rows, %d distinct, %d missing", n, ids, missing)
    dups = con.execute(f"SELECT rop_id, count(*) FROM read_parquet('{final}') WHERE rop_id IS NOT NULL "
                       f"GROUP BY 1 HAVING count(*) > 1 ORDER BY 2 DESC LIMIT 20").fetchall()
    if dups or missing:
        finding("merge", "rop_id", "error", f"rop_id not unique or missing: {n - ids} duplicates, "
                f"{missing} missing", examples=dups)
        raise RuntimeError(f"rop_id not unique or missing: {n - ids} duplicates, {missing} missing; "
                           f"examples {dups[:5]}")
    rec["rows"] = n
    rec["rop_id_distinct"] = ids
    rec["sha256"] = sha256(final)


def previous_version(elements: Path) -> str:
    """The release label (vYYYY.MM) of the previous release, from the manifest.json beside its elements.parquet."""
    manifest = elements.parent / "manifest.json"
    if not manifest.exists():
        raise SystemExit(f"no manifest.json beside {elements}: cannot tell which release it is")
    version = json.loads(manifest.read_text()).get("version")
    if not re.fullmatch(r"v\d{4}\.\d{2}", str(version)):
        raise SystemExit(f"{manifest}: version {version!r} is not of the form vYYYY.MM")
    return version


def st_deprecated(a, rd: Path, rec: dict) -> None:
    """Previous-release elements no longer present: carried as deprecated rows (rop/deprecations.py)."""
    import duckdb
    from rop.deprecations import build
    final = rd / "elements.parquet"
    cols = [r[0] for r in duckdb.connect().execute(f"DESCRIBE SELECT * FROM read_parquet('{final}')").fetchall()]
    if "is_active" in cols:
        log.info("elements.parquet already has deprecated rows (stage ran before); nothing to do")
        return
    snaps = json.loads((rd / "raw_snapshots.json").read_text())
    last = previous_version(a.previous_elements)
    tmp = final.with_suffix(".tmp.parquet")
    rep = build(final, a.previous_elements, {k: Path(v["dir"]) for k, v in snaps.items()}, tmp,
                removed_in=f"v{a.version}", last_release=last)
    tmp.replace(final)
    for k, n in rep["by_source_reason"].items():
        lvl = "warn" if k.endswith(("filtered_by_rop", "absent_from_source")) else "info"
        finding("deprecated", k, lvl, f"{n} elements of {last} deprecated ({k})")
    if rep["kept_from_previous"]:
        finding("deprecated", "kept from previous", "info",
                f"{rep['kept_from_previous']} rows already deprecated in {last} kept as they are")
    log.info("deprecated rows: %s new, %s kept from %s; with a replacement: %s",
             rep["deprecated"], rep["kept_from_previous"], last, rep["with_replacement"])
    rec.update(rep, sha256=sha256(final))


def st_validate(a, rd: Path, rec: dict) -> None:
    """Element validation over every row; counts by error code, examples in the log."""
    import pyarrow.parquet as pq
    from collections import Counter
    from rop.schema import RoPElement
    from rop.validate import validate_element
    pf = pq.ParquetFile(rd / "elements.parquet")
    parse_err, codes, examples, n = Counter(), Counter(), {}, 0
    # Release-table columns added after parsing (dedup, merge) are not RoPElement
    # fields; validate the element fields only.
    fields = set(RoPElement.model_fields)
    extra = [c for c in pf.schema_arrow.names if c not in fields]
    log.info("validating RoPElement fields; release-only columns not validated: %s", extra)
    for batch in pf.iter_batches(batch_size=50_000):
        for row in batch.to_pylist():
            n += 1
            row = {k: v for k, v in row.items() if k in fields}
            for k in ("metadata_", "metadata_variants"):
                if isinstance(row.get(k), str):
                    try:
                        row[k] = json.loads(row[k])
                    except json.JSONDecodeError:
                        pass
            try:
                el = RoPElement.model_validate(row)
            except Exception as exc:
                key = f"{row.get('source_authority')}: {type(exc).__name__}"
                parse_err[key] += 1
                if parse_err[key] <= 3:
                    log.debug("schema parse error %s %s: %s", row.get("source_authority"),
                              row.get("source_code"), str(exc)[:300])
                continue
            res = validate_element(el)
            for e in getattr(res, "errors", []) + getattr(res, "warnings", []):
                code = f"{el.source_authority}: {getattr(e, 'code', getattr(e, 'rule', type(e).__name__))}"
                codes[code] += 1
                if codes[code] <= 3:
                    examples.setdefault(code, []).append(el.source_code)
                    log.debug("validation %s %s: %s", code, el.source_code, getattr(e, "message", e))
        log.info("validated %d rows", n)
    rec.update(rows=n, schema_parse_errors=dict(parse_err), validation=dict(codes))
    for k, c in parse_err.items():
        finding("validate", "schema_parse", "error", f"{c} rows do not parse as RoPElement ({k})")
    for k, c in codes.most_common():
        finding("validate", "element_rules", "warn", f"{c} rows: {k}", examples=examples.get(k))


def st_profile(a, rd: Path, rec: dict) -> None:
    """Data-quality checks on the combined table and comparison with v2026.08."""
    import duckdb
    con = duckdb.connect()
    new, old = rd / "elements.parquet", a.previous_elements
    has_active = "is_active" in [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{new}')").fetchall()]
    # Comparisons and checks are about this release's active elements; deprecated rows are reported apart.
    con.execute(f"CREATE VIEW n AS SELECT * FROM read_parquet('{new}')" + (" WHERE is_active" if has_active else ""))
    if has_active:
        dep = con.execute(f"SELECT source_authority, count(*) FROM read_parquet('{new}') WHERE NOT is_active "
                          "GROUP BY 1 ORDER BY 2 DESC").fetchall()
        rec["deprecated_by_source"] = dict(dep)
        finding("profile", "deprecated rows", "info", f"{sum(c for _, c in dep)} deprecated rows kept",
                by_source=dict(dep))
    old_active = "is_active" in [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{old}')").fetchall()]
    con.execute(f"CREATE VIEW o AS SELECT * FROM read_parquet('{old}')" + (" WHERE is_active" if old_active else ""))
    q = lambda s, p=None: con.execute(s, p or []).fetchall()

    by = q("""SELECT coalesce(a.s, b.s), coalesce(b.c, 0), coalesce(a.c, 0) FROM
              (SELECT source_authority s, count(*) c FROM n GROUP BY 1) a FULL JOIN
              (SELECT source_authority s, count(*) c FROM o GROUP BY 1) b ON a.s = b.s ORDER BY 3 DESC""")
    rec["by_source"] = {s: {"v2026.08": o_, "new": n_} for s, o_, n_ in by}
    for s, o_, n_ in by:
        lvl = "warn" if o_ and abs(n_ - o_) / o_ > 0.10 else "info"
        finding("profile", "source_count", lvl, f"{s}: {o_} -> {n_} ({n_ - o_:+d})")
    vre = "regexp_extract(source_version, '^Athena-([^-]+)-', 1)"
    vocab = q(f"""SELECT coalesce(a.v, b.v), coalesce(b.c, 0), coalesce(a.c, 0) FROM
              (SELECT {vre} v, count(*) c FROM n WHERE source_authority = 'OMOP' GROUP BY 1) a FULL JOIN
              (SELECT {vre} v, count(*) c FROM o WHERE source_authority = 'OMOP' GROUP BY 1) b
              ON a.v = b.v ORDER BY 2 DESC""")
    rec["omop_vocab"] = {v: {"v2026.08": o_, "new": n_} for v, o_, n_ in vocab}
    for v, o_, n_ in vocab:
        if (o_ and abs(n_ - o_) / o_ > 0.10) or (o_ == 0) or (n_ == 0):
            finding("profile", "omop_vocab_count", "warn", f"OMOP {v}: {o_} -> {n_}")
    colls = q("""SELECT coalesce(a.c, b.c), coalesce(b.k, 0), coalesce(a.k, 0) FROM
              (SELECT unnest(member_of_collections) c, count(*) k FROM n GROUP BY 1) a FULL JOIN
              (SELECT unnest(member_of_collections) c, count(*) k FROM o GROUP BY 1) b ON a.c = b.c ORDER BY 1""")
    rec["collections"] = {c: {"v2026.08": o_, "new": n_} for c, o_, n_ in colls}
    for c, o_, n_ in colls:
        finding("profile", "collection_count", "info" if o_ == n_ else "warn", f"{c}: {o_} -> {n_}")
    for s, in q("SELECT DISTINCT source_authority FROM n WHERE source_authority <> 'OMOP' ORDER BY 1"):
        gone, added = q("""SELECT (SELECT count(DISTINCT source_code) FROM o WHERE source_authority = $1
                                   AND source_code NOT IN (SELECT source_code FROM n WHERE source_authority = $1)),
                                  (SELECT count(DISTINCT source_code) FROM n WHERE source_authority = $1
                                   AND source_code NOT IN (SELECT source_code FROM o WHERE source_authority = $1))""", [s])[0]
        finding("profile", "codes_changed", "info", f"{s}: {gone} codes gone, {added} new since v2026.08")

    checks = {
        "duplicate rop_id": "SELECT source_authority, count(*) FROM (SELECT source_authority, rop_id FROM n GROUP BY 1, 2 HAVING count(*) > 1) GROUP BY 1",
        "project item in more than one collection": "SELECT source_authority, count(*) FROM (SELECT source_authority, source_code FROM n WHERE source_authority IN ('DataTecnica-boutique', 'AMP (SysBio FAIRplex)') GROUP BY 1, 2 HAVING count(*) > 1) GROUP BY 1",
        "empty description": "SELECT source_authority, count(*) FROM n WHERE coalesce(trim(description), '') = '' GROUP BY 1",
        "empty item": "SELECT source_authority, count(*) FROM n WHERE coalesce(trim(item), '') = '' GROUP BY 1",
        "values repeated around ' | '": "SELECT source_authority, count(*) FROM n WHERE \"values\" LIKE '% | %' AND split_part(\"values\", ' | ', 1) = split_part(\"values\", ' | ', 2) GROUP BY 1",
        "item looks like an answer ('1 = Yes')": "SELECT source_authority, count(*) FROM n WHERE regexp_matches(item, '^\\s*-?[0-9]+\\s*=\\s*\\S') GROUP BY 1",
        "NINDS code not C+digits": "SELECT source_authority, count(*) FROM n WHERE source_authority = 'NINDS-CDE' AND NOT regexp_matches(source_code, '^C[0-9]+$') GROUP BY 1",
        "description over 4000 chars": "SELECT source_authority, count(*) FROM n WHERE length(description) > 4000 GROUP BY 1",
        "description under 3 chars": "SELECT source_authority, count(*) FROM n WHERE length(trim(description)) < 3 GROUP BY 1",
        "replacement character U+FFFD": "SELECT source_authority, count(*) FROM n WHERE description LIKE '%�%' OR item LIKE '%�%' OR \"values\" LIKE '%�%' GROUP BY 1",
        "rop_id missing": "SELECT source_authority, count(*) FROM n WHERE rop_id IS NULL GROUP BY 1",
    }
    rec["checks"] = {}
    for name, sql in checks.items():
        res = {s: c for s, c in q(sql) if c}
        rec["checks"][name] = res
        if res:
            ex_sql = sql.replace("SELECT source_authority, count(*)", "SELECT source_authority, source_code, left(item, 80), left(\"values\", 80)").replace(" GROUP BY 1", " LIMIT 5")
            try:
                ex = q(ex_sql) if "count(*) FROM (" not in sql and name != "rop_id missing or duplicated" else None
            except Exception:
                ex = None
            finding("profile", name, "warn", f"{sum(res.values())} rows", by_source=res, examples=ex)
        else:
            log.info("check %-40s ok", name)
    syn = q("""SELECT source_authority, count(*) FROM n
               WHERE alternate_names IS NOT NULL AND list_contains(
                 list_transform(string_split(alternate_names, '|'), lambda x: length(trim(x)) <= 2), true)
               GROUP BY 1""")
    if syn:
        finding("profile", "synonym fragments (<=2 chars)", "warn", "rows with very short synonyms",
                by_source=dict(syn))


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", required=True)
    ap.add_argument("--run-id", default=datetime.now().strftime("%Y%m%d-%H%M%S"))
    ap.add_argument("--stages", default=",".join(STAGES))
    ap.add_argument("--resume", action="store_true", help="skip per-source ingest outputs that exist")
    ap.add_argument("--sources-dir", type=Path, default=REPO / "data/sources")
    ap.add_argument("--raw-dir", type=Path, default=REPO / "data/raw",
                    help="raw layer snapshots, shared between runs")
    ap.add_argument("--previous-elements", type=Path,
                    default=REPO / "data/sources/rop_v2026.08/v2026.08/elements.parquet")
    a = ap.parse_args()
    rd = REPO / "runs" / f"v{a.version}" / a.run_id          # staged data
    ld = REPO / "logs" / f"v{a.version}" / a.run_id          # build.log, findings, summary
    rd.mkdir(parents=True, exist_ok=True)
    logfile = runlog.setup(ld)
    log.info("staged data in %s", rd)
    if not os.environ.get("SSL_CERT_FILE"):
        # macOS framework Pythons ship without system root certificates: use certifi's.
        try:
            import certifi
            os.environ["SSL_CERT_FILE"] = certifi.where()
            log.info("SSL_CERT_FILE not set; using certifi bundle %s", certifi.where())
        except ImportError:
            log.warning("SSL_CERT_FILE not set and certifi missing: HTTPS downloads may fail")
    else:
        log.info("SSL_CERT_FILE=%s", os.environ["SSL_CERT_FILE"])
    log.info("RoP release build v%s, run %s", a.version, a.run_id)
    log.info("python %s, %s, cwd %s", platform.python_version(), platform.platform(), os.getcwd())
    try:
        commit = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--untracked-files=no"],
                               capture_output=True, text=True).stdout.strip()
    except Exception:
        commit, dirty = "?", "?"
    log.info("code commit %s%s", commit, " (uncommitted changes present)" if dirty else "")
    runlog.write_summary(version=a.version, run_id=a.run_id, code_commit=commit,
                         code_dirty=bool(dirty), log=str(logfile))
    wanted = [s.strip() for s in a.stages.split(",") if s.strip()]
    for s in wanted:
        if s not in STAGES:
            ap.error(f"unknown stage {s}")
    for s in STAGES:
        if s in wanted:
            with stage(s) as rec:
                globals()[f"st_{s}"](a, rd, rec)
    runlog.write_summary(skips={f"{s}:{r}": c for (s, r), c in runlog.SKIP_COUNTS.items()},
                         events={f"{w}:{e}": c for (w, e), c in runlog.EVENT_COUNTS.items()},
                         finished=datetime.now(timezone.utc).isoformat())
    log.info("done: %s", rd)


if __name__ == "__main__":
    main()
