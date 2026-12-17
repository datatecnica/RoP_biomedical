"""PhenX Toolkit data dictionary ingest.

PhenX makes bulk database downloads available at
https://www.phenxtoolkit.org/resources/download under CC-BY-4.0.

The DD_CSV bulk export contains one row per variable across all 983
protocols, with columns: Variable_Name, Variable_Description, Variable_Type,
Variable_Unit, Variable_Min, Variable_Max, Protocol_ID, Protocol_Name,
Domain_Name, ...

For RoP, PhenX contributes:
- Theme 8 (Clinical Instruments) — for questionnaire/scale protocols
- Theme 12 (Clinical Concepts) — for biomarker/lab/exposure variables
- Theme 4 (Ancestry & Pedigree) — demographic protocols
- Theme 5 (Biosample) — biospecimen-collection protocols

We do NOT ingest the instrument forms (DCW Word docs); we only ingest the
variable-level data dictionary, which is the metadata layer.

Download instructions:
1. Visit https://www.phenxtoolkit.org/resources/download
2. Download the latest bulk DD_CSV release (no registration required)
3. Place at data/sources/phenx/PhenX_DD_<release>.csv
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
    DownloadResult,
    IngestStats,
    extract_archive,
    http_download,
)
from rop.schema import RoPElement

logger = logging.getLogger(__name__)

from rop.runlog import note_event  # noqa: E402

_ANSWERS = "__answers__"


def _decode_mixed(raw: bytes, path: Path) -> str:
    """PhenX data dictionaries mix encodings line by line: mostly UTF-8, some
    Windows-1252 (curly quotes, ellipses), a few Latin-1. Decode each line with
    the first encoding that works, so no character is replaced by U+FFFD."""
    out = []
    for line in raw.split(b"\n"):
        for enc in ("utf-8", "cp1252", "latin-1"):  # latin-1 never fails
            try:
                out.append(line.decode(enc))
                if enc != "utf-8":
                    note_event("PhenX", f"line_decoded_as_{enc}", path.name)
                break
            except UnicodeDecodeError:
                continue
    text = "\n".join(out)
    if text.startswith("\ufeff"):  # byte-order mark: header would read '\ufeffVARNAME'
        note_event("PhenX", "byte_order_mark_removed", path.name)
        text = text[1:]
    return text


def _read_phenx_csv(path: Path) -> Iterator[dict]:
    """Rows as dicts of the named columns, plus _ANSWERS: the VALUES cell and
    every non-empty cell of an unnamed column or beyond the header, in column
    order (csv.DictReader would keep only the last of the unnamed columns).
    Same cells as rop.normalize.phenx.raw_answers reads from the raw layer."""
    import io
    rows = csv.reader(io.StringIO(_decode_mixed(path.read_bytes(), path)))
    header = next(rows, None)
    if not header:
        return
    vi = header.index("VALUES") if "VALUES" in header else None
    for r in rows:
        d = {h: (r[i] if i < len(r) else None) for i, h in enumerate(header) if h}
        if vi is not None:
            cells = [r[vi] if vi < len(r) else None]
            cells += [x for i, x in enumerate(r) if i != vi and (i >= len(header) or not header[i].strip())]
            d[_ANSWERS] = [x.strip() for x in cells if x and x.strip()]
        yield d

# Direct URL for the bulk DD_CSV ZIP. PhenX publishes this without
# authentication under CC-BY-4.0; URL is stable across releases.
PHENX_DD_CSV_URL = (
    "https://www.phenxtoolkit.org/toolkit_content/documents/data_dictionary/"
    "ALL_DD_CSV_Files.zip"
)


def download_phenx(sources_dir: Path = DEFAULT_SOURCES_DIR) -> DownloadResult:
    """Auto-download the bulk PhenX Data Dictionary CSV ZIP and extract it.

    The ZIP contains one CSV per protocol (~983 protocols). All CSVs share
    the same column structure, and the parser iterates over all of them.
    """
    phenx_dir = Path(sources_dir) / "phenx"
    zip_dest = phenx_dir / "ALL_DD_CSV_Files.zip"
    result = http_download(PHENX_DD_CSV_URL, zip_dest)
    # Extract into a sibling 'extracted' subdir (idempotent)
    extracted_dir = phenx_dir / "extracted"
    if not extracted_dir.exists() or not any(extracted_dir.rglob("*.csv")):
        extract_archive(zip_dest, extracted_dir)
    return result


def find_phenx_csvs(sources_dir: Path = DEFAULT_SOURCES_DIR) -> list[Path]:
    """Return all PhenX per-protocol DD CSV files in the staging directory.

    Looks under both the top-level phenx/ and phenx/extracted/ to handle
    both manual-staged single-file uploads and orchestrator-driven ZIP
    extraction.
    """
    phenx_dir = Path(sources_dir) / "phenx"
    csvs: list[Path] = []
    csvs.extend(phenx_dir.glob("*.csv"))
    csvs.extend((phenx_dir / "extracted").rglob("*.csv"))
    # Deduplicate while preserving order
    seen: set[Path] = set()
    out: list[Path] = []
    for c in csvs:
        if c.resolve() not in seen:
            seen.add(c.resolve())
            out.append(c)
    if not out:
        raise FileNotFoundError(
            f"No PhenX DD CSV files found in {phenx_dir}. "
            f"Run download_phenx() or place files under {phenx_dir}/."
        )
    return out


# PhenX variable type → RoP item_type
from rop.normalize.phenx import PHENX_TYPE_TO_ITEMTYPE, normalize_record  # noqa: E402,F401  (re-exported)


def ingest_phenx(
    csv_path: Path | list[Path] | None = None,
    *,
    source_version: str | None = None,
    retrieved_date: date | None = None,
    sources_dir: Path = DEFAULT_SOURCES_DIR,
) -> Iterator[RoPElement]:
    """Yield RoPElement per PhenX variable across all per-protocol DD CSVs.

    The PhenX bulk download is a ZIP of per-protocol DD CSVs (one CSV per
    protocol, ~983 protocols total). All share the same column structure.
    This function iterates over all CSVs in the staging dir.

    Parameters
    ----------
    csv_path : Path | list[Path] | None
        - None: auto-discover all CSVs under data/sources/phenx/
        - Path: parse single CSV (legacy / test fixture mode)
        - list[Path]: parse the listed CSVs

    PhenX DD CSV column names vary slightly across releases. The parser
    tolerates common variants (Variable_Name vs variable_name vs varName).
    """
    if csv_path is None:
        csv_paths = find_phenx_csvs(sources_dir)
    elif isinstance(csv_path, (list, tuple)):
        csv_paths = list(csv_path)
    else:
        csv_paths = [Path(csv_path)]
    retrieved_date = retrieved_date or date.today()
    source_version = source_version or f"PhenX-{retrieved_date.isoformat()}"

    for path in csv_paths:
        logger.debug("Parsing PhenX CSV: %s", path)
        for row in _read_phenx_csv(Path(path)):
            el = normalize_record(row, source_version=source_version, retrieved_date=retrieved_date,
                                  source_file=str(path))
            if el is not None:
                yield el


def run_ingest(sources_dir: Path = DEFAULT_SOURCES_DIR) -> IngestStats:
    stats = IngestStats(source_name="PhenX")
    t0 = time.time()
    for _ in ingest_phenx(sources_dir=sources_dir):
        stats.rows_yielded += 1
    stats.elapsed_seconds = time.time() - t0
    return stats
