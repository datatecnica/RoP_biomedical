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


sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from rop.normalize.boutique import ITEM_TYPES, extract_collection_name, normalize_row  # noqa: E402,F401


def parse_boutique_csv(filepath: Path) -> list[dict]:
    """Parse one project dictionary into rows validated by RoPElement.

    item is the variable name (Item); rop_id is assigned at the merge stage
    from the collection and the item (rop/identifiers.py).
    """
    collection_name = extract_collection_name(filepath)
    logger.info("Parsing %s (collection: %s)", filepath.name, collection_name)

    rows, skipped = [], 0
    with open(filepath, 'r', encoding='utf-8-sig', errors='replace', newline='') as f:
        csv.field_size_limit(10 * 1024 * 1024)
        reader = csv.DictReader(f)

        for row in reader:
            el = normalize_row(row, collection_name)
            if el is None:
                skipped += 1
                continue
            rows.append(el)

    logger.info("  Parsed %d CDEs from %s (%d rows without Item skipped)", len(rows), filepath.name, skipped)
    return rows


def write_parquet(all_elements: list[dict], output_path) -> None:
    """Staging table for the merge stage (full RoPElement schema enforcement happens there)."""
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

    write_parquet(all_elements, output_path)

    logger.info("✅ Boutique CDEs ingested successfully")
    logger.info("   Collections: %s",
               ", ".join(sorted(set(e["member_of_collections"][0] for e in all_elements))))


if __name__ == "__main__":
    main()
