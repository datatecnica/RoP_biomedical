"""Ingest boutique CDE collections from CSV files.

Extracts collection name from filename (e.g., "SEA-AD_cdes.csv" → "SEA-AD").
Tags each CDE with member_of_collections.

Usage:
    python scripts/ingest_boutique_cdes.py \\
        --input boutique-May4th2026 \\
        --output data/boutique/staging/boutique_cdes.parquet
"""
import argparse
import csv
import json
import logging
from pathlib import Path
import sys

import pyarrow as pa
import pyarrow.parquet as pq

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s %(message)s")
logger = logging.getLogger("boutique")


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


def parse_boutique_csv(filepath: Path) -> list[dict]:
    """Parse one project dictionary into rows validated by RoPElement.

    item is the variable name (Item); rop_id is assigned at the merge stage
    from the collection and the item (rop/identifiers.py).
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from rop.schema import RoPElement
    collection_name = extract_collection_name(filepath)
    logger.info("Parsing %s (collection: %s)", filepath.name, collection_name)

    rows, skipped = [], 0
    with open(filepath, 'r', encoding='utf-8-sig', newline='') as f:
        csv.field_size_limit(10 * 1024 * 1024)
        reader = csv.DictReader(f)

        for row in reader:
            source = row.get("Source", collection_name)
            collection = row.get("Collection", "")
            item = (row.get("Item") or "").strip()
            description = (row.get("Description") or "").strip()
            item_type = (row.get("ItemType") or "").strip()
            required = row.get("Required", "")
            values = row.get("Values", "")
            comments = row.get("Comments", "")
            if not item:
                skipped += 1
                logger.warning("row without Item in %s skipped: %s", filepath.name, description[:80])
                continue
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
            rows.append(el.model_dump(mode="json"))

    logger.info("  Parsed %d CDEs from %s (%d rows without Item skipped)", len(rows), filepath.name, skipped)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Input directory with *_cdes.csv files")
    parser.add_argument("--output", required=True, help="Output parquet file")
    args = parser.parse_args()

    input_dir = Path(args.input)
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Find all boutique CDE CSV files
    csv_files = list(input_dir.glob("*.csv"))
    logger.info("Found %d boutique CDE CSV files", len(csv_files))

    all_elements = []
    for csv_file in sorted(csv_files):
        elements = parse_boutique_csv(csv_file)
        all_elements.extend(elements)

    logger.info("Total boutique CDEs parsed: %d", len(all_elements))

    # Convert to PyArrow table
    # Simple schema - full RoPElement schema enforcement happens in merge step
    cols = [("item", pa.string()), ("description", pa.string()), ("item_type", pa.string()),
            ("cardinality", pa.string()), ("alternate_names", pa.string()),
            ("source_authority", pa.string()), ("source_code", pa.string()),
            ("source_version", pa.string()), ("source_retrieved_date", pa.string()),
            ("curation_status", pa.string()), ("member_of_collections", pa.list_(pa.string())),
            ("alternate_codes", pa.list_(pa.struct([("vocabulary", pa.string()), ("code", pa.string())]))),
            ("metadata_", pa.string())]
    schema = pa.schema(cols)
    table_data = {name: [e[name] for e in all_elements] for name, _ in cols}
    table_data["metadata_"] = [json.dumps(e["metadata_"]) for e in all_elements]

    table = pa.table(table_data, schema=schema)

    # Write parquet
    logger.info("Writing %d rows to %s", len(all_elements), output_path)
    pq.write_table(table, output_path)

    logger.info("✅ Boutique CDEs ingested successfully")
    logger.info("   Collections: %s",
               ", ".join(sorted(set(e["member_of_collections"][0] for e in all_elements))))


if __name__ == "__main__":
    main()
