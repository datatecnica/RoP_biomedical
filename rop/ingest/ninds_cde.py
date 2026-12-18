"""NINDS Common Data Elements (NINDS-CDE) ingest.

NINDS-CDE bulk export is downloaded from
https://www.commondataelements.ninds.nih.gov/ — the catalog supports a
"Show All / Export All" option that produces a single CSV containing every
CDE across all disease areas (~45K rows as of 2026-05).

The CSV ships with a UTF-8 BOM and 27 columns including built-in
cross-references (External Id Loinc, Snomed, caDSR, CDISC). These xrefs
are gold for the cross-source annotate pass — NINDS-CDE rows arrive
pre-mapped to LOINC and SNOMED concepts.

For RoP, NINDS-CDE contributes:
- Theme 8 (Clinical Instruments) — neurological assessment instruments
- Theme 12 (Clinical Concepts) — clinical findings, observations
- Theme 4 (Ancestry & Pedigree) — demographic CDEs

Same CDE ID can appear multiple times in the export with different
Classification, Population, or CRF Module values (NINDS-CDEs are reused
across studies). The parser yields one RoPElement per row; the dedup
pass during merge collapses to canonical rows with unioned metadata.

Download instructions:
1. Visit https://www.commondataelements.ninds.nih.gov/cde-catalog
2. Use the catalog's bulk export to download all CDEs as CSV
3. Place at data/sources/ninds_cde/cde-details_*.csv
"""
from __future__ import annotations

import csv
import logging
import time
from datetime import date
from pathlib import Path
from typing import Iterator

from rop.ingest._common import (
    DEFAULT_SOURCES_DIR,
    IngestStats,
)
from rop.schema import RoPElement

logger = logging.getLogger(__name__)



from rop.normalize.ninds_cde import (  # noqa: F401  (re-exported for callers)
    NINDS_TYPE_TO_ITEMTYPE, _col, _parse_xref, _strip_bom, normalize_record,
)


def find_ninds_csvs(sources_dir: Path = DEFAULT_SOURCES_DIR) -> list[Path]:
    """Return all NINDS-CDE CSV files in the staging directory."""
    ninds_dir = Path(sources_dir) / "ninds_cde"
    csvs = sorted(ninds_dir.glob("*.csv"))
    if not csvs:
        raise FileNotFoundError(
            f"No NINDS-CDE CSV found in {ninds_dir}. Download bulk catalog "
            "export from https://www.commondataelements.ninds.nih.gov/cde-catalog"
        )
    return csvs


def ingest_ninds_cde(
    csv_paths: list[Path] | Path | None = None,
    *,
    source_version: str | None = None,
    retrieved_date: date | None = None,
    sources_dir: Path = DEFAULT_SOURCES_DIR,
) -> Iterator[RoPElement]:
    """Yield RoPElement per row in the NINDS-CDE bulk CSV(s).

    Captures (when populated):
      - source_code = CDE ID (e.g., 'C00001')
      - item        = Variable Name (or CDE Name fallback)
      - description = Definition (or Short Description fallback)
      - values      = Permissible Values + PV Descriptions, normalized to pipe
      - unit_of_measure = Measurement Type (free-text, e.g. 'week', 'mg/dL')
      - plausible_min/max = Min Value / Max Value
      - cardinality, item_type per Data Type
      - metadata_:
          ninds_cde_id, ninds_classification, ninds_version, ninds_population,
          ninds_crf_module, ninds_subdomain, ninds_domain, ninds_question_text,
          ninds_xrefs (list of LOINC/SNOMED/caDSR/CDISC cross-references)
    """
    if csv_paths is None:
        csv_paths = find_ninds_csvs(sources_dir)
    elif isinstance(csv_paths, (str, Path)):
        csv_paths = [Path(csv_paths)]
    else:
        csv_paths = [Path(p) for p in csv_paths]

    retrieved_date = retrieved_date or date.today()
    source_version = source_version or f"NINDS-CDE-{retrieved_date.isoformat()}"

    for csv_path in csv_paths:
        logger.debug("Parsing NINDS-CDE CSV: %s", csv_path)
        # utf-8-sig handles the BOM that the NINDS export ships with
        with Path(csv_path).open(encoding="utf-8-sig", errors="replace") as f:
            reader = csv.DictReader(f)

            for row in reader:
                el = normalize_record(row, source_version=source_version, retrieved_date=retrieved_date)
                if el is not None:
                    yield el


def run_ingest(sources_dir: Path = DEFAULT_SOURCES_DIR) -> IngestStats:
    stats = IngestStats(source_name="NINDS-CDE")
    t0 = time.time()
    for _ in ingest_ninds_cde(sources_dir=sources_dir):
        stats.rows_yielded += 1
    stats.elapsed_seconds = time.time() - t0
    return stats
