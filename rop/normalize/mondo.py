"""Mondo: OBO term records from the raw layer -> RoP elements.

Moved unchanged from rop/ingest/mondo.py. Terms are rebuilt from the raw
OBO lines (rop.normalize.obo), identical to parsing the file.
"""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Any, Iterator

from rop.normalize.obo import obo_extract_definition, obo_extract_synonyms, obo_extract_xrefs  # noqa: F401
from rop.normalize.text import normalize_pipe_delimited
from rop.runlog import note_skip
from rop.schema import CurationStatus, ItemType, RoPElement, SourceAuthority

logger = logging.getLogger(__name__)


def normalize_term(term: dict[str, Any], *, source_version: str, retrieved_date: date) -> RoPElement | None:
    """One OBO [Term] record -> one element (None when skipped, reason counted)."""
    if term.get("is_obsolete") == "true":
        note_skip("Mondo", "obsolete", term.get("id"))
        return None
    mondo_id = term.get("id", "").strip()
    if not mondo_id.startswith("MONDO:"):
        note_skip("Mondo", "not_mondo_id", mondo_id)
        return None
    name = term.get("name", "").strip()
    if not name:
        note_skip("Mondo", "no_name", mondo_id)
        return None

    synonyms = obo_extract_synonyms(term)
    xrefs = obo_extract_xrefs(term)
    defn = obo_extract_definition(term) or name

    metadata = {"mondo_xrefs": xrefs} if xrefs else None

    try:
        return RoPElement(
            item=name[:255],
            description=defn,
            item_type=ItemType.ENUM,
            source_authority=SourceAuthority.MONDO,
            source_code=mondo_id,
            source_version=source_version,
            source_url=f"https://monarchinitiative.org/disease/{mondo_id}",
            source_retrieved_date=retrieved_date,
            alternate_names=normalize_pipe_delimited(*synonyms),
            metadata_=metadata,
            curation_status=CurationStatus.AUTO_MATCHED,
        )
    except Exception as exc:
        logger.warning("Skipped Mondo term %s: %s", mondo_id, exc)
        note_skip("Mondo", "validation_error", mondo_id)
        return None


def normalize(raw_dir: Path, *, source_version: str | None = None,
              retrieved_date: date | None = None) -> Iterator[RoPElement]:
    from rop.normalize.obo import terms_from_raw
    retrieved_date = retrieved_date or date.today()
    source_version = source_version or f"Mondo-{retrieved_date.isoformat()}"
    for term in terms_from_raw(raw_dir):
        el = normalize_term(term, source_version=source_version, retrieved_date=retrieved_date)
        if el is not None:
            yield el
