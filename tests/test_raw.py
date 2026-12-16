"""Raw layer: records are kept as published."""
from pathlib import Path

import pyarrow.parquet as pq

from rop.raw import _csv_records, _obo, decode_mixed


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
