"""DICOM data dictionary ingest.

DICOM tags are defined in the DICOM standard PS3.6 (Data Dictionary), a
public document. The most reliable programmatic source is the pydicom
library which embeds the dictionary as Python data — installing pydicom
gives you the dictionary without needing to parse PS3.6 directly.

For RoP, DICOM contributes to Theme 7 (Imaging Acquisition Metadata) — the
specific tag identifiers that scanner manufacturers / pipelines populate.

Install: `pip install pydicom`. The script will fall back gracefully if
pydicom is unavailable, recording a placeholder for v2026.04 and emitting
a deferred-ingest note.

Download instructions: none — pydicom embeds the dictionary.
"""
from __future__ import annotations

import logging
import time
from datetime import date
from pathlib import Path
from typing import Iterator

from rop.ingest._common import DEFAULT_SOURCES_DIR, IngestStats
from rop.schema import RoPElement

logger = logging.getLogger(__name__)



# DICOM Value Representation (VR) → RoP item_type mapping.
# Reference: DICOM PS3.5 §6.2.
from rop.normalize.dicom import DICOM_VR_TO_ITEMTYPE, normalize_entry  # noqa: E402,F401  (re-exported)


def ingest_dicom(
    *,
    source_version: str = "DICOM-2024",
    retrieved_date: date | None = None,
) -> Iterator[RoPElement]:
    """Yield one RoPElement per DICOM data dictionary entry.

    Uses pydicom's embedded DicomDictionary if available. The dictionary maps
    tag tuples (group, element) → (VR, VM, name, retired_flag, keyword).
    """
    retrieved_date = retrieved_date or date.today()
    try:
        from pydicom._dicom_dict import DicomDictionary
    except ImportError:
        logger.warning("pydicom not installed; skipping DICOM ingest. "
                       "Run: pip install pydicom")
        return

    for tag_int, (vr, vm, name, retired, keyword) in DicomDictionary.items():
        el = normalize_entry(tag_int, vr, vm, name, retired, keyword,
                             source_version=source_version, retrieved_date=retrieved_date)
        if el is not None:
            yield el


def run_ingest(sources_dir: Path = DEFAULT_SOURCES_DIR) -> IngestStats:
    stats = IngestStats(source_name="DICOM")
    t0 = time.time()
    for _ in ingest_dicom():
        stats.rows_yielded += 1
    stats.elapsed_seconds = time.time() - t0
    return stats
