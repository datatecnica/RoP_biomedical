"""DUO: class or term records from the raw layer -> RoP elements.

Moved unchanged from rop/ingest/duo.py. DUO ships as OWL; records are rebuilt
from the raw triples (rop.normalize.owl), or from OBO lines if a release
ever ships OBO again (rop.normalize.obo).
"""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Any, Iterator

from rop.normalize.obo import obo_extract_definition, obo_extract_synonyms
from rop.normalize.text import normalize_pipe_delimited
from rop.runlog import note_skip
from rop.schema import CurationStatus, ItemType, RoPElement, SourceAuthority

logger = logging.getLogger(__name__)


def normalize_term(term: dict[str, Any], *, source_version: str, retrieved_date: date) -> RoPElement | None:
    """One DUO class (OWL) or term (OBO) -> one element (None when skipped, reason counted)."""
    if term.get("is_obsolete") == "true":
        note_skip("DUO", "obsolete", term.get("id"))
        return None
    duo_id = term.get("id", "").strip()
    if not duo_id.startswith("DUO:"):
        note_skip("DUO", "not_duo_id", duo_id)
        return None
    name = term.get("name", "").strip()
    if not name:
        note_skip("DUO", "no_name", duo_id)
        return None

    if "iri" in term:  # OWL
        synonyms = list(term.get("synonyms") or []) + ([term["shorthand"]] if term.get("shorthand") else [])
        defn = term.get("definition") or name
    else:
        synonyms = obo_extract_synonyms(term)
        defn = obo_extract_definition(term) or name

    try:
        return RoPElement(
            item=name[:255],
            description=defn,
            item_type=ItemType.ENUM,
            source_authority=SourceAuthority.DUO,
            source_code=duo_id,
            source_version=source_version,
            source_url=f"http://purl.obolibrary.org/obo/{duo_id.replace(':', '_')}",
            source_retrieved_date=retrieved_date,
            alternate_names=normalize_pipe_delimited(*synonyms),
            collection="RoP-Core-Governance",
            curation_status=CurationStatus.AUTO_MATCHED,
        )
    except Exception as exc:
        logger.warning("Skipped DUO term %s: %s", duo_id, exc)
        note_skip("DUO", "validation_error", duo_id)
        return None


def normalize(raw_dir: Path, *, source_version: str | None = None,
              retrieved_date: date | None = None) -> Iterator[RoPElement]:
    retrieved_date = retrieved_date or date.today()
    source_version = source_version or f"DUO-{retrieved_date.isoformat()}"
    if (Path(raw_dir) / "owl_triples.parquet").exists():
        from rop.normalize.owl import classes_from_raw as records
    else:
        from rop.normalize.obo import terms_from_raw as records
    for term in records(raw_dir):
        el = normalize_term(term, source_version=source_version, retrieved_date=retrieved_date)
        if el is not None:
            yield el
