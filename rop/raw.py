"""Raw layer: each source's records exactly as published.

The ingestion layer writes what a source publishes and nothing else: original
field names, original values, published relationships verbatim. Normalization
(rop.normalize) reads these tables and writes the RoP element and relationship
tables; the raw tables are kept beside them, so every normalized row can be
traced to, and re-derived from, the record it came from.

Only two things happen to the bytes here, both lossless:
  - text decoding (PhenX mixes UTF-8 and Windows-1252 line by line; a leading
    byte-order mark is not part of the first column's name);
  - each record gets _source_file and _row (1-based record number in that file)
    so normalized rows can point back to it.

A snapshot is identified by the checksum of its inputs and written once to
data/raw/<source>/<sha16>/ (Athena alone is 1.2 GB of CSV, so runs share
snapshots instead of copying them). Every snapshot has a raw_manifest.json:
input files with SHA-256, tables with row counts, reader version.

Tables by source:
  athena     CONCEPT, CONCEPT_SYNONYM, CONCEPT_RELATIONSHIP, VOCABULARY,
             RELATIONSHIP (all columns as text, tab-delimited, no quoting)
  ninds_cde  cde_details: the export's columns as published
  phenx      variables: every data-dictionary row; unnamed columns after
             VALUES kept as _unnamed_<column number>
  cdisc      sdtm_terminology: the tab-delimited release as published
  hpo, mondo obo_lines: one row per stanza line (stanza, id, tag, value with
             any {annotations} and ! comments left in place)
  duo        owl_triples: subject, predicate, object, object_kind, lang,
             datatype; nested restrictions as blank nodes _:bN
  dicom      dictionary: pydicom's data dictionary entries, as pydicom has them
  bids       schema_objects: one row per object in the schema YAML files,
             value as JSON
  boutique   one table per project dictionary CSV, columns as published
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import sys
from pathlib import Path
from typing import Callable, Iterable

import pyarrow as pa
import pyarrow.parquet as pq

logger = logging.getLogger(__name__)

READER_VERSION = "2"  # 2: CSVs decoded line by line, no cell size limit, PhenX top-level files
DEFAULT_RAW_ROOT = Path("data/raw")


# ---------------------------------------------------------------- helpers

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def decode_mixed(raw: bytes) -> tuple[str, dict[str, int]]:
    """Decode line by line with the first encoding that works (UTF-8, then
    Windows-1252, then Latin-1, which never fails). Returns the text and the
    number of lines decoded with each encoding."""
    out, counts = [], {}
    for line in raw.split(b"\n"):
        for enc in ("utf-8", "cp1252", "latin-1"):
            try:
                out.append(line.decode(enc))
                counts[enc] = counts.get(enc, 0) + 1
                break
            except UnicodeDecodeError:
                continue
    text = "\n".join(out)
    if text.startswith("﻿"):
        text = text[1:]
        counts["byte_order_mark"] = 1
    return text, counts


def _write_rows(rows: Iterable[dict], path: Path, columns: list[str] | None = None,
                batch: int = 200_000) -> int:
    """Write dict rows as an all-text parquet table, column order kept.

    With columns given, rows are streamed in batches (OBO lines, large files);
    without, all rows are read first to collect every column name."""
    if columns is None:
        rows = list(rows)
        columns = []
        for r in rows:
            for k in r:
                if k not in columns:
                    columns.append(k)
    schema = pa.schema([(c, pa.string()) for c in columns])
    n, buf = 0, []
    with pq.ParquetWriter(path, schema, compression="zstd") as w:
        def flush():
            w.write_table(pa.table({c: pa.array([None if r.get(c) is None else str(r.get(c)) for r in buf],
                                                type=pa.string()) for c in columns}, schema=schema))
        for r in rows:
            buf.append(r)
            if len(buf) >= batch:
                flush(); n += len(buf); buf = []
        if buf or n == 0:
            flush(); n += len(buf)
    return n


def _csv_records(text: str, path: Path, delimiter: str = ",") -> Iterable[dict]:
    """CSV records as published. Header cells that are empty become
    _unnamed_<column number>; cells beyond the header become _extra_<n>."""
    csv.field_size_limit(sys.maxsize)  # Python's default (131,072 characters) is below some published cells
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    header = next(reader, None) or []
    names = [h if h.strip() else f"_unnamed_{i + 1}" for i, h in enumerate(header)]
    seen: dict[str, int] = {}
    for i, n in enumerate(names):  # duplicate header names are made distinct, never merged
        if n in seen:
            seen[n] += 1
            names[i] = f"{n}__{seen[n]}"
        else:
            seen[n] = 1
    for rownum, r in enumerate(reader, start=1):
        rec = {"_source_file": path.name, "_row": rownum}
        for i, v in enumerate(r):
            rec[names[i] if i < len(names) else f"_extra_{i + 1}"] = v
        yield rec


# ---------------------------------------------------------------- readers
# Each reader returns (input files, {table name: writer(path) -> rows}).

def _athena(src: Path):
    tables = ["CONCEPT", "CONCEPT_SYNONYM", "CONCEPT_RELATIONSHIP", "VOCABULARY", "RELATIONSHIP"]
    files = [src / f"{t}.csv" for t in tables]

    def writer(csv_path: Path):
        def w(out: Path) -> int:
            import duckdb
            con = duckdb.connect()
            # Athena CSVs are tab-delimited without quoting; read every column as text.
            con.execute(f"COPY (SELECT * FROM read_csv('{csv_path}', delim='\\t', header=true, quote='', "
                        f"escape='', all_varchar=true, strict_mode=false)) TO '{out}' "
                        f"(FORMAT parquet, COMPRESSION zstd)")
            return con.execute(f"SELECT count(*) FROM read_parquet('{out}')").fetchone()[0]
        return w
    return files, {t.lower(): writer(f) for t, f in zip(tables, files)}


def _single_csv(files: list[Path], table: str, delimiter: str = ",", mixed: bool = False):
    """mixed: PhenX files mix encodings by design, so non-UTF-8 lines are only
    logged at debug level. Every other CSV is decoded the same way (a stray
    cp1252 byte must neither stop the build nor become U+FFFD), with a warning."""
    def w(out: Path) -> int:
        recs = []
        for f in files:
            text, counts = decode_mixed(f.read_bytes())
            other = {k: v for k, v in counts.items() if k not in ("utf-8", "byte_order_mark")}
            if other:
                (logger.debug if mixed else logger.warning)("%s: lines not in UTF-8, decoded as %s", f.name, other)
            recs.extend(_csv_records(text, f, delimiter))
        return _write_rows(recs, out)
    return files, {table: w}


def _obo(obo_path: Path):
    def w(out: Path) -> int:
        def lines():
          stanza, term_id = "header", None
          with obo_path.open(encoding="utf-8") as f:
            for lineno, line in enumerate(f, start=1):
                line = line.rstrip("\n")
                s = line.strip()
                if not s:
                    continue
                if s.startswith("[") and s.endswith("]"):
                    stanza, term_id = s[1:-1], None
                    continue
                tag, sep, value = line.partition(": ")
                if not sep:
                    tag, value = line, None
                if tag == "id":
                    term_id = value
                yield {"stanza": stanza, "id": term_id, "tag": tag, "value": value,
                       "_source_file": obo_path.name, "_row": lineno}
        # 'id' is the first tag of a stanza, so every later line carries it; the
        # id line itself is kept as a row like any other.
        return _write_rows(lines(), out, ["stanza", "id", "tag", "value", "_source_file", "_row"])
    return [obo_path], {"obo_lines": w}


def _owl(owl_path: Path):
    def w(out: Path) -> int:
        import xml.etree.ElementTree as ET
        RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
        XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
        rows, counter = [], [0]

        def iri(tag: str) -> str:  # '{ns}local' -> 'ns' + 'local'
            return tag[1:].replace("}", "", 1) if tag.startswith("{") else tag

        def node(el) -> str:
            about = el.get(f"{RDF}about") or el.get(f"{RDF}nodeID")
            if about:
                return about
            counter[0] += 1
            return f"_:b{counter[0]}"

        def walk(el, subj: str):
            if el.tag != f"{RDF}Description":
                rows.append({"subject": subj, "predicate": iri(f"{RDF}type"), "object": iri(el.tag),
                             "object_kind": "iri"})
            for child in el:
                pred = iri(child.tag)
                res = child.get(f"{RDF}resource")
                if res is not None:
                    rows.append({"subject": subj, "predicate": pred, "object": res, "object_kind": "iri"})
                elif len(child):
                    for inner in child:
                        b = node(inner)
                        rows.append({"subject": subj, "predicate": pred, "object": b,
                                     "object_kind": "blank" if b.startswith("_:") else "iri"})
                        walk(inner, b)
                else:
                    rows.append({"subject": subj, "predicate": pred, "object": child.text,
                                 "object_kind": "literal", "lang": child.get(XML_LANG),
                                 "datatype": child.get(f"{RDF}datatype")})

        root = ET.parse(owl_path).getroot()
        for el in root:
            walk(el, node(el))
        for r in rows:
            r["_source_file"] = owl_path.name
        return _write_rows(rows, out, ["subject", "predicate", "object", "object_kind", "lang",
                                       "datatype", "_source_file"])
    return [owl_path], {"owl_triples": w}


def _sssom(path: Path):
    """SSSOM mapping set: the '#' metadata header (YAML) as lines, and the TSV rows
    with the columns as published."""
    def header(out: Path) -> int:
        rows = []
        with path.open(encoding="utf-8") as f:
            for lineno, line in enumerate(f, start=1):
                if not line.startswith("#"):
                    break
                rows.append({"line": line.rstrip("\n")[1:], "_source_file": path.name, "_row": lineno})
        return _write_rows(rows, out, ["line", "_source_file", "_row"])

    def mappings(out: Path) -> int:
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines(keepends=True)
        skip = 0
        while skip < len(lines) and lines[skip].startswith("#"):
            skip += 1
        # _row numbers data rows as for every CSV source (header excluded)
        return _write_rows(_csv_records("".join(lines[skip:]), path, "\t"), out)
    return [path], {"sssom_header": header, "mappings": mappings}


def _dicom():
    def w(out: Path) -> int:
        import pydicom
        from pydicom.datadict import DicomDictionary, RepeatersDictionary
        rows = []
        for src, d in (("DicomDictionary", DicomDictionary), ("RepeatersDictionary", RepeatersDictionary)):
            for tag, entry in d.items():
                vr, vm, name, retired, keyword = entry
                rows.append({"dictionary": src, "tag": f"{tag:08X}" if isinstance(tag, int) else str(tag),
                             "vr": vr, "vm": vm, "name": name, "retired": retired, "keyword": keyword,
                             "pydicom_version": pydicom.__version__})
        return _write_rows(rows, out)
    return [], {"dictionary": w}


def _bids(schema_dir: Path):
    files = sorted(schema_dir.rglob("*.yaml"))

    def w(out: Path) -> int:
        import yaml
        rows = []
        for f in files:
            try:
                data = yaml.safe_load(f.read_text(encoding="utf-8"))
            except yaml.YAMLError as exc:
                raise ValueError(f"BIDS schema file does not parse: {f}") from exc
            rel = str(f.relative_to(schema_dir))
            if isinstance(data, dict):
                for key, value in data.items():
                    rows.append({"file": rel, "key": str(key), "value_json": json.dumps(value, default=str)})
            else:
                rows.append({"file": rel, "key": None, "value_json": json.dumps(data, default=str)})
        return _write_rows(rows, out, ["file", "key", "value_json"])
    return files, {"schema_objects": w}


def readers(sources_dir: Path) -> dict[str, Callable[[], tuple[list[Path], dict]]]:
    """Source name -> function returning (input files, table writers)."""
    from rop.ingest.bids import find_bids_schema_dir
    from rop.ingest.duo import find_duo_obo
    from rop.ingest.hpo import find_hpo_obo
    from rop.ingest.hp_umls import find_hp_umls_file
    from rop.ingest.mondo import find_mondo_obo
    from rop.ingest.ninds_cde import find_ninds_csvs
    from rop.ingest.phenx import find_phenx_csvs
    s = Path(sources_dir)
    return {
        "athena": lambda: _athena(s / "athena"),
        "ninds_cde": lambda: _single_csv(find_ninds_csvs(s), "cde_details"),
        "phenx": lambda: _single_csv(sorted(find_phenx_csvs(s)), "variables", mixed=True),
        "cdisc": lambda: _single_csv([s / "cdisc" / "SDTM_Terminology.txt"], "sdtm_terminology",
                                     delimiter="\t"),
        "hpo": lambda: _obo(find_hpo_obo(s)),
        "hp_umls": lambda: _sssom(find_hp_umls_file(s)),
        "mondo": lambda: _obo(find_mondo_obo(s)),
        "duo": lambda: (_owl if find_duo_obo(s).suffix == ".owl" else _obo)(find_duo_obo(s)),
        "dicom": _dicom,
        "bids": lambda: _bids(find_bids_schema_dir(s)),
        "boutique": lambda: _boutique(s / "boutique"),
    }


def _boutique(d: Path):
    files = sorted(d.glob("*.csv"))
    if not files:
        raise FileNotFoundError(f"no boutique CSVs in {d}")
    return files, {f.stem: _single_csv([f], f.stem)[1][f.stem] for f in files}


def write_snapshot(source: str, sources_dir: Path, raw_root: Path = DEFAULT_RAW_ROOT) -> Path:
    """Write (or reuse) the raw snapshot of one source; returns its directory."""
    files, writers = readers(sources_dir)[source]()
    inputs = {str(f): sha256_file(f) for f in files}
    if source == "dicom":
        import pydicom
        inputs["pydicom"] = pydicom.__version__
    key = hashlib.sha256(json.dumps([READER_VERSION, sorted(inputs.items())]).encode()).hexdigest()[:16]
    out = Path(raw_root) / source / key
    manifest = out / "raw_manifest.json"
    if manifest.exists():
        logger.info("raw %s: snapshot %s already written, reused", source, key)
        return out
    out.mkdir(parents=True, exist_ok=True)
    tables = {}
    for name, w in writers.items():
        n = w(out / f"{name}.parquet")
        tables[name] = {"rows": n, "file": f"{name}.parquet"}
        logger.info("raw %s.%s: %d rows", source, name, n)
    manifest.write_text(json.dumps({"source": source, "snapshot": key, "reader_version": READER_VERSION,
                                    "inputs": inputs, "tables": tables}, indent=2))
    return out
