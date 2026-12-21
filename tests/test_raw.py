"""Raw layer: records are kept as published."""
from pathlib import Path

import pyarrow.parquet as pq

from rop.raw import _csv_records, _obo, _sssom, decode_mixed


def test_unnamed_and_duplicate_columns_are_kept():
    text = "VARNAME,VALUES,,,X,X\nPX1,1 = Yes,2 = No,9 = Refused,a,b\n"
    (rec,) = list(_csv_records(text, Path("dd.csv")))
    assert rec["VALUES"] == "1 = Yes"
    assert rec["_unnamed_3"] == "2 = No" and rec["_unnamed_4"] == "9 = Refused"
    assert rec["X"] == "a" and rec["X__2"] == "b"  # never merged
    assert rec["_source_file"] == "dd.csv" and rec["_row"] == 1


def test_cells_beyond_the_header_are_kept():
    (rec,) = list(_csv_records("A,B\n1,2,3\n", Path("f.csv")))
    assert rec["_extra_3"] == "3"


def test_decode_mixed_lines_and_bom():
    raw = "﻿VARNAME\n".encode("utf-8") + "R’s name\n".encode("cp1252") + "café\n".encode("utf-8")
    text, counts = decode_mixed(raw)
    assert text.splitlines() == ["VARNAME", "R’s name", "café"]
    assert counts["cp1252"] == 1 and counts["byte_order_mark"] == 1


def test_obo_lines_verbatim(tmp_path):
    obo = tmp_path / "t.obo"
    obo.write_text('format-version: 1.2\n\n[Term]\nid: MONDO:1\nname: a, b\n'
                   'xref: DOID:4 {source="MONDO:equivalentTo"} ! disease\nis_a: MONDO:0 ! root\n')
    _, writers = _obo(obo)
    out = tmp_path / "o.parquet"
    assert writers["obo_lines"](out) == 5
    rows = pq.read_table(out).to_pylist()
    xref = next(r for r in rows if r["tag"] == "xref")
    assert xref["value"] == 'DOID:4 {source="MONDO:equivalentTo"} ! disease'
    assert xref["id"] == "MONDO:1" and xref["stanza"] == "Term"
    assert rows[0]["stanza"] == "header" and rows[0]["tag"] == "format-version"


def test_sssom_header_and_rows_verbatim(tmp_path):
    f = tmp_path / "m.sssom.tsv"
    f.write_text("# curie_map:\n#   HP: http://purl.obolibrary.org/obo/HP_\n"
                 "# license: https://w3id.org/sssom/license/unspecified\n"
                 "subject_id\tobject_id\tpredicate_id\tmapping_justification\n"
                 "umls:C0000727\tHP:0033400\toboinowl:hasDbXref\tsemapv:MappingChaining\n")
    _, writers = _sssom(f)
    assert writers["sssom_header"](tmp_path / "h.parquet") == 3
    head = pq.read_table(tmp_path / "h.parquet").to_pylist()
    assert head[2]["line"] == " license: https://w3id.org/sssom/license/unspecified"
    assert writers["mappings"](tmp_path / "m.parquet") == 1
    (row,) = pq.read_table(tmp_path / "m.parquet").to_pylist()
    assert (row["subject_id"], row["object_id"], row["predicate_id"]) == \
        ("umls:C0000727", "HP:0033400", "oboinowl:hasDbXref")
    assert row["mapping_justification"] == "semapv:MappingChaining" and row["_row"] == "1"


def test_boutique_without_csvs_raises(tmp_path):
    import pytest
    from rop.raw import readers
    (tmp_path / "boutique").mkdir()
    with pytest.raises(FileNotFoundError):
        readers(tmp_path)["boutique"]()
