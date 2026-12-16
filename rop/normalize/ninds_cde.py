"""NINDS-CDE: raw export rows -> RoP elements.

Moved unchanged from rop/ingest/ninds_cde.py: what each row becomes is the
same; only where the row comes from changed (the raw layer, rop/raw.py,
table cde_details). Every change to a value is a counted event or skip.
"""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Iterator

from rop.runlog import note_event, note_skip
from rop.schema import CurationStatus, ItemType, RoPElement, SourceAuthority

logger = logging.getLogger(__name__)

RAW_TABLE = "cde_details.parquet"


# NINDS Data Type → RoP item_type. Real values seen in the export:
# "Numeric Values", "Alphanumeric", "Date or Date & Time", "Date", "Time"
NINDS_TYPE_TO_ITEMTYPE: dict[str, ItemType] = {
    "numeric values": ItemType.NUMERIC,
    "numeric": ItemType.NUMERIC,
    "number": ItemType.NUMERIC,
    "integer": ItemType.NUMERIC,
    "alphanumeric": ItemType.STRING,
    "text": ItemType.STRING,
    "string": ItemType.STRING,
    "date": ItemType.DATE,
    "date or date & time": ItemType.DATE,
    "date & time": ItemType.DATE,
    "time": ItemType.STRING,
}


def _strip_bom(s: str) -> str:
    """Strip UTF-8 BOM from a string (NINDS CSV header has \ufeff prefix)."""
    return s.lstrip("\ufeff")


def _col(row: dict, *names: str) -> str:
    """Tolerant column lookup with BOM-stripped key matching."""
    for n in names:
        for k in (n, n.lower(), n.upper(), _strip_bom(n)):
            if k in row and row[k] is not None:
                return str(row[k]).strip()
        # Also try matching against BOM-stripped row keys
        for raw_key in row:
            if _strip_bom(raw_key) == n and row[raw_key] is not None:
                return str(row[raw_key]).strip()
    return ""


def _parse_xref(vocab: str, raw: str) -> list[str]:
    """Split semicolon/comma-delimited xref values; emit normalized 'VOCAB:CODE'."""
    if not raw or raw.strip() in ("", "-", "N/A", "n/a", "None"):
        return []
    out = []
    for token in raw.replace(";", ",").split(","):
        token = token.strip()
        if not token:
            continue
        if ":" in token:
            out.append(token)
        else:
            out.append(f"{vocab}:{token}")
    return out


def normalize_record(row: dict, *, source_version: str, retrieved_date: date) -> RoPElement | None:
    """One export row -> one element (None when the row is skipped, with the reason counted)."""
    # The export has Windows line endings inside quoted fields; the raw layer
    # keeps them, elements use '\n'.
    if any(isinstance(v, str) and "\r\n" in v for v in row.values()):
        note_event("NINDS-CDE", "crlf_to_lf", row.get("CDE ID"))
        row = {k: v.replace("\r\n", "\n") if isinstance(v, str) else v for k, v in row.items()}
    cde_id = _col(row, "CDE ID", "CDE_ID")
    if not cde_id:
        note_skip("NINDS-CDE", "no_cde_id", list(row.values())[:3])
        return None

    # NINDS export occasionally has malformed rows where the CDE ID
    # column contains long descriptive text (e.g., classification
    # descriptions or citation paragraphs). Real CDE IDs are
    # always short (e.g., 'C00001', 'C12345'). Skip rows where
    # the value is too long to be a real ID.
    if len(cde_id) > 40:
        logger.debug("Skipping NINDS row — CDE ID looks malformed: %s",
                     cde_id[:60])
        note_skip("NINDS-CDE", "malformed_cde_id", cde_id[:60])
        return None

    cde_name = _col(row, "CDE Name", "CDE_Name")
    variable_name = _col(row, "Variable Name", "VariableName")
    definition = _col(row, "Definition")
    short_desc = _col(row, "Short Description")
    question_text = _col(row, "Question Text")
    permissible = _col(row, "Permissible Values")
    pv_desc = _col(row, "PV Descriptions")
    data_type = _col(row, "Data Type").lower()
    population = _col(row, "Population")
    classification = _col(row, "Classification (e.g., Core)",
                          "Classification")
    version_number = _col(row, "Version Number")
    crf_module = _col(row, "CRF Module / Guideline",
                      "CRF Module/Guideline", "CRF Module")
    subdomain = _col(row, "Subdomain Name", "Sub-Domain", "Subdomain")
    domain = _col(row, "Domain Name", "Domain")
    min_value = _col(row, "Min Value")
    max_value = _col(row, "Max Value")
    measurement_type_raw = _col(row, "Measurement Type") or ""
    # Measurement Type column sometimes contains citation text
    # instead of actual units. Drop if it's longer than the field
    # max (64 chars) — real units are short ('week', 'mg/dL', etc.)
    if len(measurement_type_raw) > 64:
        measurement_type = None
    else:
        measurement_type = measurement_type_raw or None
    ext_loinc = _col(row, "External Id Loinc", "External Id LOINC")
    ext_snomed = _col(row, "External Id Snomed", "External Id SNOMED")
    ext_cadsr = _col(row, "External Id caDSR", "External Id CaDSR")
    ext_cdisc = _col(row, "External Id CDISC")

    item = variable_name or cde_name
    description = definition or short_desc or cde_name
    if not item or not description:
        note_skip("NINDS-CDE", "no_item_or_description", cde_id)
        return None

    item_type = NINDS_TYPE_TO_ITEMTYPE.get(data_type)

    plausible_min = None
    plausible_max = None
    if item_type is ItemType.NUMERIC:
        try:
            plausible_min = float(min_value) if min_value else None
            plausible_max = float(max_value) if max_value else None
            if (plausible_min is not None and plausible_max is not None
                    and plausible_min > plausible_max):
                plausible_min, plausible_max = None, None
        except ValueError:
            plausible_min = plausible_max = None

    values_field = None
    if permissible:
        if pv_desc:
            if pv_desc == permissible:
                note_event("NINDS-CDE", "values_repeated_as_descriptions", cde_id)
            values_field = f"{permissible} | {pv_desc}"
        else:
            values_field = permissible
        values_field = values_field.replace(";", "|").strip()

    # Cross-references — built into NINDS export, gold for annotate pass
    xrefs: list[str] = []
    xrefs.extend(_parse_xref("LOINC", ext_loinc))
    xrefs.extend(_parse_xref("SNOMED", ext_snomed))
    xrefs.extend(_parse_xref("caDSR", ext_cadsr))
    xrefs.extend(_parse_xref("CDISC", ext_cdisc))

    metadata = {
        "ninds_cde_id": cde_id,
        "ninds_classification": classification or None,
        "ninds_version": version_number or None,
        "ninds_population": population or None,
        "ninds_crf_module": crf_module or None,
        "ninds_subdomain": subdomain or None,
        "ninds_domain": domain or None,
        "ninds_question_text": question_text or None,
        "ninds_xrefs": xrefs if xrefs else None,
    }
    metadata = {k: v for k, v in metadata.items() if v}

    collections = []
    if domain:
        collections.append(f"NINDS-{domain}")
    if subdomain and subdomain != domain:
        parent = f"NINDS-{domain}" if domain else "NINDS"
        collections.append(f"{parent}-{subdomain}")

    try:
        return RoPElement(
            item=item[:255],
            description=description[:8000],
            item_type=item_type,
            values=values_field,
            source_authority=SourceAuthority.NINDS_CDE,
            source_code=cde_id,
            source_version=source_version,
            source_url="https://www.commondataelements.ninds.nih.gov/",
            source_retrieved_date=retrieved_date,
            unit_of_measure=measurement_type,
            unit_vocabulary="free-text" if measurement_type else None,
            plausible_min=plausible_min,
            plausible_max=plausible_max,
            member_of_collections=collections,
            metadata_=metadata,
            curation_status=CurationStatus.AUTO_MATCHED,
        )
    except Exception as exc:
        logger.warning("Skipped NINDS-CDE %s: %s", cde_id, exc)
        note_skip("NINDS-CDE", "validation_error", cde_id)
        return None


def normalize(raw_dir: Path, *, source_version: str | None = None,
              retrieved_date: date | None = None) -> Iterator[RoPElement]:
    import pyarrow.parquet as pq
    retrieved_date = retrieved_date or date.today()
    source_version = source_version or f"NINDS-CDE-{retrieved_date.isoformat()}"
    for batch in pq.ParquetFile(Path(raw_dir) / RAW_TABLE).iter_batches(batch_size=50_000):
        for row in batch.to_pylist():
            el = normalize_record(row, source_version=source_version, retrieved_date=retrieved_date)
            if el is not None:
                yield el
