"""DICOM: data dictionary entries from the raw layer -> RoP elements.

Moved unchanged from rop/ingest/dicom.py. The raw layer (table dictionary)
holds pydicom's DicomDictionary and RepeatersDictionary as pydicom has them;
elements come from DicomDictionary, as before.
"""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Iterator

from rop.runlog import note_skip
from rop.schema import CurationStatus, ItemType, RoPElement, SourceAuthority

logger = logging.getLogger(__name__)

RAW_TABLE = "dictionary.parquet"


DICOM_VR_TO_ITEMTYPE: dict[str, ItemType] = {
    "AE": ItemType.STRING, "AS": ItemType.STRING, "AT": ItemType.STRING,
    "CS": ItemType.ENUM,   "DA": ItemType.DATE,   "DS": ItemType.NUMERIC,
    "DT": ItemType.DATE,   "FL": ItemType.NUMERIC, "FD": ItemType.NUMERIC,
    "IS": ItemType.NUMERIC, "LO": ItemType.STRING, "LT": ItemType.STRING,
    "OB": ItemType.BINARY, "OD": ItemType.BINARY, "OF": ItemType.BINARY,
    "OL": ItemType.BINARY, "OV": ItemType.BINARY, "OW": ItemType.BINARY,
    "PN": ItemType.STRING, "SH": ItemType.STRING, "SL": ItemType.NUMERIC,
    "SQ": ItemType.STRING, "SS": ItemType.NUMERIC, "ST": ItemType.STRING,
    "SV": ItemType.NUMERIC, "TM": ItemType.STRING, "UC": ItemType.STRING,
    "UI": ItemType.STRING, "UL": ItemType.NUMERIC, "UN": ItemType.BINARY,
    "UR": ItemType.STRING, "US": ItemType.NUMERIC, "UT": ItemType.STRING,
    "UV": ItemType.NUMERIC,
}


def normalize_entry(tag_int: int, vr: str, vm: str, name: str, retired: str, keyword: str, *,
                    source_version: str, retrieved_date: date) -> RoPElement | None:
    """One dictionary entry -> one element (None when skipped, reason counted)."""
    if retired:
        note_skip("DICOM", "retired_tag", keyword)
        return None
    # Format tag as standard DICOM (group,element)
    group = (tag_int >> 16) & 0xFFFF
    element = tag_int & 0xFFFF
    tag_str = f"({group:04X},{element:04X})"

    # First VR if multi-valued; some DICOM tags have multiple VRs
    primary_vr = vr.split(" or ")[0] if " or " in vr else vr
    item_type = DICOM_VR_TO_ITEMTYPE.get(primary_vr.upper())

    # Cardinality from VM (Value Multiplicity)
    cardinality = "single"
    if vm and vm not in ("1",):
        cardinality = "multiple" if vm.endswith("n") or "-" in vm else "single"

    try:
        return RoPElement(
            item=keyword[:255] if keyword else name[:255],
            description=name,
            item_type=item_type,
            cardinality=cardinality,
            source_authority=SourceAuthority.DICOM,
            source_code=tag_str,
            source_version=source_version,
            source_retrieved_date=retrieved_date,
            collection="RoP-Core-Imaging",
            metadata_={
                "dicom_vr": primary_vr,
                "dicom_vm": vm,
                "dicom_keyword": keyword,
            },
            curation_status=CurationStatus.AUTO_MATCHED,
        )
    except Exception as exc:
        logger.warning("Skipped DICOM tag %s: %s", tag_str, exc)
        note_skip("DICOM", "validation_error", tag_str)
        return None


def normalize(raw_dir: Path, *, source_version: str = "DICOM-2024",
              retrieved_date: date | None = None) -> Iterator[RoPElement]:
    import pyarrow.parquet as pq
    retrieved_date = retrieved_date or date.today()
    for r in pq.read_table(Path(raw_dir) / RAW_TABLE).to_pylist():
        if r["dictionary"] != "DicomDictionary":
            continue
        el = normalize_entry(int(r["tag"], 16), r["vr"], r["vm"], r["name"], r["retired"], r["keyword"],
                             source_version=source_version, retrieved_date=retrieved_date)
        if el is not None:
            yield el
