"""PhenX: raw data-dictionary rows -> RoP elements.

Moved unchanged from rop/ingest/phenx.py; the rows now come from the raw
layer (rop/raw.py, table variables), where the dbGaP layout is kept as
published: the first answer under VALUES, the others in columns
_unnamed_<n> (and _extra_<n> past the header) after it.
"""
from __future__ import annotations

import logging
import re
from datetime import date
from pathlib import Path
from typing import Iterator

from rop.runlog import note_event, note_skip
from rop.schema import CurationStatus, ItemType, RoPElement, SourceAuthority

logger = logging.getLogger(__name__)

RAW_TABLE = "variables.parquet"
_ANSWERS = "__answers__"
_POS = re.compile(r"^_(?:unnamed|extra)_(\d+)$")


PHENX_TYPE_TO_ITEMTYPE: dict[str, ItemType] = {
    "numeric": ItemType.NUMERIC,
    "integer": ItemType.NUMERIC,
    "decimal": ItemType.NUMERIC,
    "categorical": ItemType.ENUM,
    "categoric": ItemType.ENUM,
    "encoded": ItemType.ENUM,
    "string": ItemType.STRING,
    "text": ItemType.STRING,
    "date": ItemType.DATE,
    "datetime": ItemType.DATE,
}


def raw_answers(row: dict) -> list[str]:
    """VALUES and every later unnamed cell, in column order, non-empty only.
    (All 1,190 PhenX files put VALUES before every unnamed column.)"""
    cells = [(0, row.get("VALUES"))]
    cells += sorted(((int(m.group(1)), v) for k, v in row.items() if (m := _POS.match(k))),
                    key=lambda t: t[0])
    return [v.strip() for _, v in cells if v and v.strip()]


def col(row: dict, *names: str) -> str:
    for n in names:
        for k in (n, n.lower(), n.upper(), n.replace("_", " ")):
            if k in row and row[k] is not None:
                return str(row[k]).strip()
    return ""


def normalize_record(row: dict, *, source_version: str, retrieved_date: date,
                     source_file: str | None = None) -> RoPElement | None:
    """One data-dictionary row -> one element (None when skipped, reason counted)."""
    source_file = source_file or row.get("_source_file")
    var_name = col(row, "Variable_Name", "variable_name", "Variable", "VARNAME")
    if not var_name:
        note_skip("PhenX", "no_variable_name", source_file)
        return None

    description = (
        col(row, "Variable_Description", "Description", "definition", "VARDESC")
        or var_name
    )
    var_type = col(row, "Variable_Type", "type", "DataType", "TYPE").lower()
    unit = col(row, "Variable_Unit", "Unit", "Units", "UNITS") or None
    v_min = col(row, "Variable_Min", "Min", "Minimum", "MIN")
    v_max = col(row, "Variable_Max", "Max", "Maximum", "MAX")
    protocol_id = col(row, "Protocol_ID", "ProtocolID", "Protocol")
    protocol_name = col(row, "Protocol_Name", "ProtocolName")
    domain = col(row, "Domain_Name", "Domain")
    # dbGaP layout: the first answer is under VALUES, the rest in the
    # unnamed columns after it; all of them are kept, in order.
    answers = row.get(_ANSWERS)
    if answers is None:  # raw-layer row: VALUES, then the unnamed columns in column order
        answers = raw_answers(row)
    value_set = "|".join(a.replace("|", "/") for a in answers) if answers else \
        col(row, "Variable_Values", "Values", "Codes")
    if len(answers) > 1:
        note_event("PhenX", "answers_in_unnamed_columns", var_name)

    item_type = PHENX_TYPE_TO_ITEMTYPE.get(var_type)

    plausible_min = None
    plausible_max = None
    if item_type is ItemType.NUMERIC:
        try:
            plausible_min = float(v_min) if v_min else None
            plausible_max = float(v_max) if v_max else None
            # Skip degenerate inverted bounds rather than fail validation
            if (plausible_min is not None and plausible_max is not None
                    and plausible_min > plausible_max):
                plausible_min, plausible_max = None, None
        except ValueError:
            plausible_min = plausible_max = None

    metadata = {
        "phenx_protocol_id": protocol_id or None,
        "phenx_protocol_name": protocol_name or None,
        "phenx_domain": domain or None,
    }
    metadata = {k: v for k, v in metadata.items() if v}

    try:
        return RoPElement(
            item=var_name[:255],
            description=description[:8000],
            item_type=item_type,
            values=value_set or None,
            source_authority=SourceAuthority.PHENX,
            source_code=var_name,
            source_version=source_version,
            source_url=f"https://www.phenxtoolkit.org/protocols/view/{protocol_id}"
                      if protocol_id else None,
            source_retrieved_date=retrieved_date,
            unit_of_measure=unit,
            unit_vocabulary="free-text" if unit else None,
            plausible_min=plausible_min,
            plausible_max=plausible_max,
            member_of_collections=[f"PhenX-{protocol_id}"] if protocol_id else [],
            metadata_=metadata or None,
            curation_status=CurationStatus.AUTO_MATCHED,
        )
    except Exception as exc:
        logger.warning("Skipped PhenX %s: %s", var_name, exc)
        note_skip("PhenX", "validation_error", var_name)
        return None


def normalize(raw_dir: Path, *, source_version: str | None = None,
              retrieved_date: date | None = None) -> Iterator[RoPElement]:
    import pyarrow.parquet as pq
    retrieved_date = retrieved_date or date.today()
    source_version = source_version or f"PhenX-{retrieved_date.isoformat()}"
    for batch in pq.ParquetFile(Path(raw_dir) / RAW_TABLE).iter_batches(batch_size=50_000):
        for row in batch.to_pylist():
            el = normalize_record(row, source_version=source_version, retrieved_date=retrieved_date)
            if el is not None:
                yield el
