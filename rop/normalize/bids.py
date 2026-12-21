"""BIDS: schema objects from the raw layer -> RoP elements.

Moved unchanged from rop/ingest/bids.py. The raw layer (table schema_objects)
holds every top-level entry of every schema YAML file, value as JSON;
elements come from the files under objects/, as before.
"""
from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path
from typing import Any, Iterator

from rop.runlog import note_skip
from rop.schema import CurationStatus, ItemType, RoPElement, SourceAuthority

logger = logging.getLogger(__name__)

RAW_TABLE = "schema_objects.parquet"


def normalize_object(key: Any, defn: Any, category: str, *, source_version: str,
                     retrieved_date: date) -> RoPElement | None:
    """One schema object -> one element (None when skipped, reason counted)."""
    if not isinstance(defn, dict):
        note_skip("BIDS", "definition_not_mapping", key)
        return None
    display_name = defn.get("display_name") or key
    description = defn.get("description") or display_name
    if not isinstance(description, str):
        description = str(description)

    metadata = {"bids_category": category}
    if "type" in defn:
        metadata["bids_type"] = str(defn["type"])
    if "format" in defn:
        metadata["bids_format"] = str(defn["format"])
    if "value" in defn:
        metadata["bids_value"] = str(defn["value"])

    # Coarse item_type assignment
    bids_type = (defn.get("type") or "").lower()
    item_type: ItemType | None = None
    if bids_type in ("number", "integer", "float"):
        item_type = ItemType.NUMERIC
    elif bids_type == "boolean":
        item_type = ItemType.ENUM
    elif bids_type == "string":
        item_type = ItemType.STRING
    elif bids_type in ("array", "object"):
        item_type = ItemType.STRING

    try:
        return RoPElement(
            item=str(key)[:255],
            description=description.strip(),
            item_type=item_type,
            source_authority=SourceAuthority.BIDS,
            source_code=f"BIDS:{category}:{key}",
            source_version=source_version,
            source_retrieved_date=retrieved_date,
            collection="RoP-Core-Imaging",
            metadata_=metadata,
            curation_status=CurationStatus.AUTO_MATCHED,
        )
    except Exception as exc:
        logger.warning("Skipped BIDS %s/%s: %s", category, key, exc)
        return None


def normalize(raw_dir: Path, *, source_version: str | None = None,
              retrieved_date: date | None = None) -> Iterator[RoPElement]:
    import pyarrow.parquet as pq
    retrieved_date = retrieved_date or date.today()
    source_version = source_version or f"BIDS-{retrieved_date.isoformat()}"
    rows = pq.read_table(Path(raw_dir) / RAW_TABLE).to_pylist()
    use_objects = any(r["file"].startswith("objects/") for r in rows)
    for r in rows:
        if use_objects and not r["file"].startswith("objects/"):
            continue
        if r["key"] is None:  # file whose top level is not a mapping
            note_skip("BIDS", "yaml_not_mapping", r["file"])
            continue
        el = normalize_object(r["key"], json.loads(r["value_json"]), Path(r["file"]).parent.name,
                              source_version=source_version, retrieved_date=retrieved_date)
        if el is not None:
            yield el
