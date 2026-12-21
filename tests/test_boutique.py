"""Project collections: one element per (collection, item), whatever the file names."""
import json
from collections import Counter

import pyarrow as pa
import pyarrow.parquet as pq

from rop.normalize import boutique


def _raw(tmp_path, tables: dict[str, list[dict]]):
    for name, rows in tables.items():
        pq.write_table(pa.Table.from_pylist(rows), tmp_path / f"{name}.parquet")
    (tmp_path / "raw_manifest.json").write_text(json.dumps({"tables": list(tables)}))
    return tmp_path


def _row(item, desc, source=""):
    return {"Item": item, "Description": desc, "ItemType": "string", "Source": source}


def test_project_file_wins_over_combined_file_in_any_name_order(tmp_path):
    raw = _raw(tmp_path, {
        # ASAP sorts before the combined file, NACC after it
        "ASAP_cdes": [_row("age", "ASAP own")],
        "CARD_and_PathND_cdes": [_row("age", "combined", "ASAP|NACC"), _row("sex", "combined", "NACC")],
        "NACC_cdes": [_row("age", "NACC own")],
    })
    by_coll, unknown, overlaps = boutique.collections(raw)
    assert overlaps == {"ASAP": ["age"], "NACC": ["age"]}
    assert not unknown
    els = list(boutique.normalize(raw))
    ids = Counter((e["member_of_collections"][0], e["source_code"]) for e in els)
    assert all(c == 1 for c in ids.values())
    desc = {(e["member_of_collections"][0], e["source_code"]): e["description"] for e in els}
    assert desc[("ASAP", "age")] == "ASAP own"
    assert desc[("NACC", "age")] == "NACC own"
    assert desc[("NACC", "sex")] == "combined"          # combined-only items are kept
    assert desc[("CARD-PathND", "age")] == "combined"   # every combined row stays in CARD-PathND


def test_repeated_item_in_one_table_is_kept_once(tmp_path):
    raw = _raw(tmp_path, {"CARD_and_PathND_cdes": [_row("x", "first", "NACC|NACC"), _row("x", "second")]})
    els = list(boutique.normalize(raw))
    assert sorted((e["member_of_collections"][0], e["description"]) for e in els) == \
        [("CARD-PathND", "first"), ("NACC", "first")]
