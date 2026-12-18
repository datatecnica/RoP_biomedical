"""Athena (OMOP vocabularies): raw concept rows -> RoP elements.

Moved unchanged from rop/ingest/athena.py. Concepts, synonyms, vocabulary
versions and LOINC six-axis links come from the raw layer (tables concept,
concept_synonym, vocabulary, concept_relationship), read in file order.
"""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Any, Iterator

from rop.normalize.text import normalize_pipe_delimited
from rop.runlog import note_skip
from rop.schema import CurationStatus, ItemType, RoPElement, SourceAuthority

logger = logging.getLogger(__name__)


OMOP_DOMAIN_TO_ITEMTYPE: dict[str, ItemType] = {
    "Measurement": ItemType.NUMERIC,
    "Observation": ItemType.STRING,
    "Condition": ItemType.ENUM,
    "Drug": ItemType.ENUM,
    "Procedure": ItemType.ENUM,
    "Device": ItemType.STRING,
    "Unit": ItemType.STRING,
    "Specimen": ItemType.ENUM,
}


LOINC_AXIS_RELATIONSHIPS: dict[str, str] = {
    "Has component":   "axis_component",
    "Has property":    "axis_property",
    "Has time aspect": "axis_time",
    "Has system":      "axis_system",
    "Has scale type":  "axis_scale",
    "Has method type": "axis_method",
}


def normalize_concept(row: dict, *, vocab_versions: dict[str, str], synonyms: dict[int, list[str]],
                      six_axis_map: dict[int, dict[str, str]], retrieved_date: date,
                      standard_only: bool = True, skip_loinc: bool = False,
                      nonstandard_vocabs: frozenset[str] | set[str] = frozenset()) -> RoPElement | None:
    """One CONCEPT row -> one element (None when skipped, reason counted)."""
    try:
        concept_id = int(row["concept_id"])
    except (KeyError, ValueError, TypeError):
        return None

    if standard_only and (row.get("standard_concept") or "").strip() != "S":
        if not ((row.get("vocabulary_id") or "").strip() in nonstandard_vocabs
                and not (row.get("invalid_reason") or "").strip()):
            note_skip("OMOP", f"non_standard:{(row.get('vocabulary_id') or '').strip()}", row.get("concept_id"))
            return None

    vocab_id = (row.get("vocabulary_id") or "").strip()
    if not vocab_id:
        note_skip("OMOP", "no_vocabulary_id", row.get("concept_id"))
        return None
    if skip_loinc and vocab_id == "LOINC":
        note_skip("OMOP", "loinc_skipped_by_flag", row.get("concept_id"))
        return None

    concept_name = (row.get("concept_name") or "").strip()
    concept_code = (row.get("concept_code") or "").strip()
    domain = (row.get("domain_id") or "").strip()
    if not concept_name:
        note_skip("OMOP", "no_concept_name", row.get("concept_id"))
        return None

    item_type = OMOP_DOMAIN_TO_ITEMTYPE.get(domain)
    # LOINC synonyms in Athena include RELATEDNAMES2, one ';'-delimited list
    alt_names = normalize_pipe_delimited(
        *synonyms.get(concept_id, []),
        split_on=(";",) if (row.get("vocabulary_id") or "").strip() == "LOINC" else ())

    metadata = {
        "omop_concept_id": concept_id,
        "omop_domain_id": domain or None,
        "omop_concept_class_id": (row.get("concept_class_id") or "").strip() or None,
        "omop_standard_concept": (row.get("standard_concept") or "").strip() or None,
        "omop_vocabulary_id": vocab_id,
    }
    metadata = {k: v for k, v in metadata.items() if v is not None}

    # LOINC six-axis enrichment from CONCEPT_RELATIONSHIP
    if vocab_id == "LOINC" and concept_id in six_axis_map:
        metadata.update(six_axis_map[concept_id])

    try:
        return RoPElement(
            item=concept_name[:255],
            description=concept_name,
            item_type=item_type,
            source_authority=SourceAuthority.OMOP,
            source_code=concept_code or str(concept_id),
            source_version=f"Athena-{vocab_id}-{vocab_versions.get(vocab_id, 'unknown')}",
            source_url=f"https://athena.ohdsi.org/search-terms/terms/{concept_id}",
            source_retrieved_date=retrieved_date,
            alternate_names=alt_names,
            canonical_concept_id=concept_id,
            metadata_=metadata,
            curation_status=CurationStatus.AUTO_MATCHED,
        )
    except Exception as exc:
        logger.warning("Skipped OMOP concept %s: %s", concept_id, exc)
        note_skip("OMOP", "validation_error", concept_id)
        return None


def _iter_raw(raw_dir: Path, table: str, columns: list[str] | None = None) -> Iterator[dict[str, Any]]:
    import pyarrow.parquet as pq
    for batch in pq.ParquetFile(Path(raw_dir) / f"{table}.parquet").iter_batches(
            batch_size=200_000, columns=columns):
        yield from batch.to_pylist()


def vocab_versions_from_raw(raw_dir: Path) -> dict[str, str]:
    out = {}
    for r in _iter_raw(raw_dir, "vocabulary"):
        vid = (r.get("vocabulary_id") or "").strip()
        if vid:
            out[vid] = (r.get("vocabulary_version") or "").strip() or "unknown"
    return out


def synonyms_from_raw(raw_dir: Path) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    for r in _iter_raw(raw_dir, "concept_synonym", ["concept_id", "concept_synonym_name"]):
        try:
            cid = int(r["concept_id"])
        except (TypeError, ValueError):
            continue
        syn = (r.get("concept_synonym_name") or "").strip()
        if syn:
            out.setdefault(cid, []).append(syn)
    return out


def six_axis_from_raw(raw_dir: Path) -> dict[int, dict[str, str]]:
    """Same result as the file version: LOINC concept -> {axis field: part name},
    last valid link in file order winning."""
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    c = pq.read_table(Path(raw_dir) / "concept.parquet", columns=["concept_id", "concept_name", "vocabulary_id"])
    c = c.filter(pc.equal(pc.utf8_trim_whitespace(c["vocabulary_id"]), "LOINC"))  # as the file version strips
    loinc_names = {}
    for cid, name in zip(c["concept_id"].to_pylist(), c["concept_name"].to_pylist()):
        try:
            cid = int(cid)
        except (TypeError, ValueError):
            continue
        name = (name or "").strip()
        if name:
            loinc_names[cid] = name
    six: dict[int, dict[str, str]] = {}
    rels = list(LOINC_AXIS_RELATIONSHIPS)
    for batch in pq.ParquetFile(Path(raw_dir) / "concept_relationship.parquet").iter_batches(
            batch_size=1_000_000, columns=["concept_id_1", "concept_id_2", "relationship_id", "invalid_reason"]):
        batch = batch.filter(pc.is_in(pc.utf8_trim_whitespace(batch["relationship_id"]), value_set=__import__("pyarrow").array(rels)))
        for r in batch.to_pylist():
            if (r.get("invalid_reason") or "").strip():
                continue
            try:
                c1, c2 = int(r["concept_id_1"]), int(r["concept_id_2"])
            except (TypeError, ValueError):
                continue
            if c1 not in loinc_names or not loinc_names.get(c2):
                continue
            six.setdefault(c1, {})[LOINC_AXIS_RELATIONSHIPS[r["relationship_id"].strip()]] = loinc_names[c2]
    return six


def normalize(raw_dir: Path, *, retrieved_date: date | None = None, standard_only: bool = True,
              skip_loinc: bool = False, nonstandard_vocabs: frozenset[str] | set[str] = frozenset(),
              source_version: str | None = None) -> Iterator[RoPElement]:
    """source_version is per vocabulary (Athena-<vocab>-<version>); the argument is ignored."""
    retrieved_date = retrieved_date or date.today()
    vocab_versions = vocab_versions_from_raw(raw_dir)
    synonyms = synonyms_from_raw(raw_dir)
    six_axis_map = {} if skip_loinc else six_axis_from_raw(raw_dir)
    logger.info("Athena (raw): %d vocabularies, %d concepts have synonyms, %d LOINC concepts have six-axis "
                "enrichment", len(vocab_versions), len(synonyms), len(six_axis_map))
    for row in _iter_raw(raw_dir, "concept"):
        el = normalize_concept(row, vocab_versions=vocab_versions, synonyms=synonyms, six_axis_map=six_axis_map,
                               retrieved_date=retrieved_date, standard_only=standard_only, skip_loinc=skip_loinc,
                               nonstandard_vocabs=nonstandard_vocabs)
        if el is not None:
            yield el
