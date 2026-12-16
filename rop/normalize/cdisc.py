"""CDISC SDTM Terminology: raw rows -> RoP elements.

Moved unchanged from rop/ingest/cdisc.py; rows come from the raw layer
(rop/raw.py, table sdtm_terminology). Codelist membership is also kept as a
published relationship ('Codelist Code') in rop/normalize/relationships.py.
"""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Iterator

from rop.normalize.text import normalize_pipe_delimited
from rop.runlog import note_skip
from rop.schema import CurationStatus, ItemType, RoPElement, SourceAuthority

logger = logging.getLogger(__name__)

RAW_TABLE = "sdtm_terminology.parquet"


def normalize_record(row: dict, *, source_version: str, retrieved_date: date) -> RoPElement | None:
    """One terminology row -> one element (None when skipped, reason counted)."""
    code = (row.get("Code") or row.get("code") or "").strip()
    if not code:
        note_skip("CDISC", "no_code", list(row.values())[:3])
        return None
    sub_value = (row.get("CDISC Submission Value") or
                row.get("CDISC Submission") or "").strip()
    preferred = (row.get("NCI Preferred Term") or
                row.get("Preferred Term") or "").strip()
    defn = (row.get("CDISC Definition") or
           row.get("Definition") or "").strip()
    synonyms = (row.get("CDISC Synonym(s)") or
               row.get("Synonyms") or "").strip()
    codelist_name = (row.get("Codelist Name") or "").strip()

    item = sub_value or preferred or code
    description = defn or preferred or sub_value or item

    metadata = {}
    if codelist_name:
        metadata["cdisc_codelist"] = codelist_name
    if (cl_code := (row.get("Codelist Code") or "").strip()):
        metadata["cdisc_codelist_code"] = cl_code

    try:
        return RoPElement(
            item=item[:255],
            description=description,
            item_type=ItemType.ENUM,
            source_authority=SourceAuthority.CDISC,
            source_code=code,
            source_version=source_version,
            source_url="https://evs.nci.nih.gov/ftp1/CDISC/SDTM/",
            source_retrieved_date=retrieved_date,
            alternate_names=normalize_pipe_delimited(synonyms, split_on=(";",)),
            metadata_=metadata or None,
            curation_status=CurationStatus.AUTO_MATCHED,
        )
    except Exception as exc:
        logger.warning("Skipped CDISC %s: %s", code, exc)
        note_skip("CDISC", "validation_error", code)
        return None


def normalize(raw_dir: Path, *, source_version: str | None = None,
              retrieved_date: date | None = None) -> Iterator[RoPElement]:
    import json
    import pyarrow.parquet as pq
    retrieved_date = retrieved_date or date.today()
    if not source_version:  # the release date in the input file name, as the file parser does
        inputs = json.loads((Path(raw_dir) / "raw_manifest.json").read_text())["inputs"]
        stem = Path(next(iter(inputs))).stem
        tok = next((t for t in stem.replace("_", " ").split()
                    if len(t) == 10 and t[4] == "-" and t[7] == "-"), None)
        source_version = f"CDISC-SDTM-{tok or retrieved_date.isoformat()}"
    for batch in pq.ParquetFile(Path(raw_dir) / RAW_TABLE).iter_batches(batch_size=50_000):
        for row in batch.to_pylist():
            el = normalize_record(row, source_version=source_version, retrieved_date=retrieved_date)
            if el is not None:
                yield el
