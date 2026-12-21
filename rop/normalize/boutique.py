"""Project collections (DataTecnica boutique): raw dictionary rows -> RoP elements.

Moved from scripts/ingest_boutique_cdes.py and the boutique stage of
scripts/build_release.py. Rows come from the raw layer (one table per
project CSV). Collection assignment is a normalization step: every row of
the combined file belongs to CARD-PathND, and also to each programme named
in its Source tag (SOURCE_TO_COLLECTION; Path-ND rows only to CARD-PathND).
An element is one (collection, item): when a project has its own table and
also appears in the combined file, the project's own row is used.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterator

from rop.runlog import note_skip
from rop.schema import RoPElement

logger = logging.getLogger("boutique")

COMBINED_TABLE = "CARD_and_PathND_cdes"
SOURCE_TO_COLLECTION = {"Answer ALS": "Answer ALS", "NACC": "NACC", "BDR": "BDR",
                        "ASAP": "ASAP", "BDSA": "BDSA", "PARTS": "PART", "SEA-AD": "SEA-AD"}


def extract_collection_name(filepath: Path) -> str:
    """Extract collection name from filename (e.g., 'SEA-AD_cdes.csv' → 'SEA-AD')."""
    name = filepath.stem  # Remove .csv
    if name.endswith("_cdes") or name.endswith("_CDEs"):
        name = name[:-5]  # Remove _cdes/_CDEs suffix
    # Handle special cases
    if "Answer ALS" in name:
        name = "Answer-ALS"
    elif "CARD_and_PathND" in name:
        name = "CARD-PathND"
    elif name.startswith("GP2"):
        name = "GP2"  # GP2_39 → GP2
    return name


# Project dictionaries use free item types; map them to the element ItemType.
# The original type stays in metadata_.boutique_item_type.
ITEM_TYPES = {"integer": "numeric", "numeric": "numeric", "float": "numeric",
              "string": "string", "urls": "string", "email address": "string", "object": "string",
              "array": "string", "enum": "enum", "date": "date", "boolean": "binary"}


def normalize_row(row: dict, collection_name: str) -> dict | None:
    """One dictionary row -> one element as a dict (None when skipped, reason counted)."""
    source = row.get("Source", collection_name)
    collection = row.get("Collection", "")
    item = (row.get("Item") or "").strip()
    description = (row.get("Description") or "").strip()
    item_type = (row.get("ItemType") or "").strip()
    required = row.get("Required", "")
    values = row.get("Values", "")
    comments = row.get("Comments", "")
    if not item:
        note_skip("DataTecnica-boutique", "no_item", description[:80])
        return None
    metadata = {
        "boutique_source": source,
        "boutique_collection": collection,
        "boutique_item": item,
        "boutique_item_type": item_type,
        "boutique_required": required,
        "boutique_values": values,
        "boutique_comments": comments,
        "alternate_description": row.get("AlternateDescription", ""),
        "priority": row.get("Priority", ""),
        "related_cdes": row.get("Related_CDEs", ""),
        "nacc_variable": row.get("nacc_variable", ""),
        "nacc_mapping": row.get("nacc_mapping", ""),
        "original_item": row.get("original_item", ""),
        "original_values": row.get("original_values", ""),
        "value_mapping": row.get("value_mapping", ""),
    }
    alt = "|".join(t.strip() for t in (row.get("AlternateItemNames") or "").split("|") if t.strip())
    try:
        el = RoPElement(
            item=item[:255],
            description=description or f"{item} ({collection})",
            item_type=ITEM_TYPES.get(item_type.lower()),
            cardinality="multiple" if item_type.lower() == "array" else "single",
            alternate_names=alt or None,
            priority=(row.get("Priority") or "").strip() or None,
            source_authority="DataTecnica-boutique",
            source_code=item,
            source_version="2026.05",
            source_retrieved_date="2026-05-04",
            member_of_collections=[collection_name],
            curation_status="expert-curated",
            metadata_={k: v for k, v in metadata.items() if v},
        )
    except Exception as exc:  # one bad row must not stop the build; it is counted
        logger.warning("Skipped project row %s (%s): %s", item, collection_name, exc)
        note_skip("DataTecnica-boutique", "validation_error", item)
        return None
    return el.model_dump(mode="json")


def collections(raw_dir: Path) -> tuple[dict[str, list[dict]], set[str], dict[str, list[str]]]:
    """Rows per collection from the raw tables, one row per (collection, item).

    An element is identified by its collection and item (rop_id '<collection>:<item>'),
    so the split does not depend on file-name order. A project's own table is read
    first; a combined-file row for the same (collection, item) is not used, and is
    reported. Within one table the first row of an item is kept; the others are
    counted as skips (duplicate_item).

    Returns ({collection: rows}, Source tags with no collection,
             {collection: items found in both the project file and the combined file}).
    """
    import json
    import pyarrow.parquet as pq
    tables = json.loads((Path(raw_dir) / "raw_manifest.json").read_text())["tables"]
    out: dict[str, dict[str, dict]] = {}
    unknown: set[str] = set()
    overlaps: dict[str, list[str]] = {}

    from_project_file: set[tuple[str, str]] = set()

    def add(coll: str, row: dict, from_combined: bool) -> None:
        item = (row.get("Item") or "").strip()
        rows = out.setdefault(coll, {})
        if not item:  # kept, so normalize_row counts the skip
            rows[f"\0{len(rows)}"] = row
        elif item not in rows:
            rows[item] = row
            if not from_combined:
                from_project_file.add((coll, item))
        elif rows[item] is row:  # the same row reached twice (a Source tag repeated)
            pass
        elif from_combined and (coll, item) in from_project_file:
            overlaps.setdefault(coll, []).append(item)
        else:  # the same item twice in one table
            note_skip("DataTecnica-boutique", "duplicate_item", f"{coll}:{item}")

    # Project files first, then the combined file, so a project's own row wins.
    for name in sorted(tables, key=lambda n: n == COMBINED_TABLE):
        rows = pq.read_table(Path(raw_dir) / f"{name}.parquet").to_pylist()
        combined = name == COMBINED_TABLE
        for row in rows:
            add(extract_collection_name(Path(f"{name}.csv")), row, combined)
            if not combined:
                continue
            for t in (x.strip() for x in (row.get("Source") or "").split("|")):
                if t in SOURCE_TO_COLLECTION:
                    add(extract_collection_name(Path(f"{SOURCE_TO_COLLECTION[t]}_cdes.csv")), row, True)
                elif t and t != "Path-ND":
                    unknown.add(t)
    return {c: list(r.values()) for c, r in out.items()}, unknown, overlaps


def normalize(raw_dir: Path, **_) -> Iterator[dict]:
    by_collection, _, _ = collections(raw_dir)
    for name, rows in sorted(by_collection.items()):
        for row in rows:
            el = normalize_row(row, name)
            if el is not None:
                yield el
