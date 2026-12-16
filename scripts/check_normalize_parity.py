#!/usr/bin/env python3
"""Parity check for the normalization move: elements normalized from the raw
layer must equal (1) elements from the old file parser and (2) a previous run's
staging table, field by field.

    python scripts/check_normalize_parity.py --source ninds_cde \
        --raw-dir data/raw/ninds_cde/<snapshot> --staging runs/v2026.12/run4/staging/ninds_cde.parquet
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

INGEST_FN = {"ninds_cde": "ingest_ninds_cde", "phenx": "ingest_phenx", "cdisc": "ingest_cdisc",
             "hpo": "ingest_hpo", "mondo": "ingest_mondo", "duo": "ingest_duo",
             "dicom": "ingest_dicom", "bids": "ingest_bids", "athena": "ingest_athena"}
IGNORE = {"source_retrieved_date", "source_version", "id", "created_at", "updated_at"}


def key(d: dict) -> tuple:
    return (d.get("source_authority"), (d.get("metadata_") or {}).get("omop_vocabulary_id"), d.get("source_code"))


def norm(d: dict) -> dict:
    return {k: v for k, v in d.items() if k not in IGNORE}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--raw-dir", type=Path, required=True)
    ap.add_argument("--sources-dir", type=Path, default=Path("data/sources"))
    ap.add_argument("--staging", type=Path)
    a = ap.parse_args()
    day = date(2026, 12, 16)
    new = [e.model_dump(mode="json") for e in importlib.import_module(f"rop.normalize.{a.source}")
           .normalize(a.raw_dir, source_version="x", retrieved_date=day)]
    ing = importlib.import_module(f"rop.ingest.{a.source}")
    import inspect
    fn = getattr(ing, INGEST_FN[a.source])
    kw = {"source_version": "x", "retrieved_date": day}
    if "sources_dir" in inspect.signature(fn).parameters:
        kw["sources_dir"] = a.sources_dir
    old = [e.model_dump(mode="json") for e in fn(**kw)]
    # Row order depends on file listing order, not content: compare sorted.
    srt = lambda rows: sorted(rows, key=lambda d: (str(d.get("source_code")), json.dumps(norm(d), sort_keys=True, default=str)))
    new, old = srt(new), srt(old)
    report = {"normalized_from_raw": len(new), "from_file_parser": len(old)}
    diffs = [(i, k) for i, (x, y) in enumerate(zip(new, old)) for k in x if norm(x).get(k) != norm(y).get(k)]
    report["rows_differing_from_file_parser"] = len({i for i, _ in diffs})
    report["fields_differing"] = sorted({k for _, k in diffs})[:20]
    if diffs:
        i, k = diffs[0]
        report["first_difference"] = {"row": i, "field": k, "raw": new[i].get(k), "file": old[i].get(k)}
    if a.staging:
        import pyarrow.parquet as pq
        st = sorted(pq.read_table(a.staging).to_pylist(),
                    key=lambda d: (str(d.get("source_code")), str(d.get("item")), str(d.get("description")),
                                   str(d.get("values")), str(d.get("member_of_collections"))))
        new = sorted(new, key=lambda d: (str(d.get("source_code")), str(d.get("item")), str(d.get("description")),
                                         str(d.get("values")), str(d.get("member_of_collections"))))
        report["previous_run_staging"] = len(st)
        sk = {(r.get("source_authority"), r.get("source_code")) for r in st}
        nk = {(r.get("source_authority"), r.get("source_code")) for r in new}
        report["codes_only_in_previous_run"] = len(sk - nk)
        report["codes_only_now"] = len(nk - sk)
        fields = ["item", "description", "item_type", "values", "alternate_names", "unit_of_measure",
                  "plausible_min", "plausible_max", "member_of_collections"]
        mism, example = {}, {}
        if len(st) == len(new):  # same input, same order: compare row by row
            for i, (r, s) in enumerate(zip(new, st)):
                for f in fields:
                    x, y = r.get(f), s.get(f)
                    if isinstance(x, list) or isinstance(y, list):
                        x, y = list(x or []), list(y or [])
                    if (x or None) != (y or None):
                        mism[f] = mism.get(f, 0) + 1
                        example.setdefault(f, {"row": i, "code": r.get("source_code"), "now": x, "before": y})
        else:
            mism["row_count"] = f"{len(new)} vs {len(st)}"
        report["examples_previous_run"] = example
        report["fields_differing_from_previous_run"] = mism
    print(json.dumps(report, indent=1, default=str))
    sys.exit(1 if report["rows_differing_from_file_parser"] or len(new) != len(old) else 0)


if __name__ == "__main__":
    main()
