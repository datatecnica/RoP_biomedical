"""OBO term records rebuilt from the raw layer (rop.raw, table obo_lines).

The raw table keeps every non-blank line of the OBO file with its stanza type
and term id. Blank lines and stanza headers are rebuilt: OBO requires each
stanza to start with its 'id:' tag (checked for hp.obo and mondo-edit.obo:
20,609 and 36,148 stanzas, none otherwise), so a header goes before every
'id:' line and before the first line of a stanza type that has no id. The
rebuilt lines go through the same parser as the file (parse_obo_lines).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Iterator

from rop.normalize.text import normalize_id

RAW_TABLE = "obo_lines.parquet"


def lines_from_raw(raw_dir: Path) -> Iterator[str]:
    import pyarrow.parquet as pq
    prev_stanza = "header"
    for batch in pq.ParquetFile(Path(raw_dir) / RAW_TABLE).iter_batches(
            batch_size=200_000, columns=["stanza", "tag", "value", "_row"]):
        for r in batch.to_pylist():
            if r["stanza"] != "header" and (r["tag"] == "id" or r["stanza"] != prev_stanza):
                yield ""
                yield f"[{r['stanza']}]"
            prev_stanza = r["stanza"]
            yield r["tag"] if r["value"] is None else f"{r['tag']}: {r['value']}"
    yield ""


def terms_from_raw(raw_dir: Path) -> Iterator[dict[str, Any]]:
    yield from parse_obo_lines(lines_from_raw(raw_dir))


def parse_obo_lines(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    """parse_obo over any line source (a file, or lines rebuilt from the raw layer)."""
    current: dict[str, Any] | None = None
    in_term = False

    if True:  # indentation kept from the file-reading version
        for raw_line in lines:
            line = raw_line.rstrip("\n").strip()
            if not line:
                if current is not None:
                    yield current
                    current = None
                in_term = False
                continue

            if line == "[Term]":
                if current is not None:
                    yield current
                current = {"_kind": "Term"}
                in_term = True
                continue

            if line.startswith("[") and line.endswith("]"):
                # Other stanza types (Typedef, Instance) — ignore for now
                if current is not None:
                    yield current
                    current = None
                in_term = False
                continue

            if not in_term or current is None:
                continue

            if ": " not in line:
                continue
            key, _, value = line.partition(": ")

            # Inline comments after the value are stripped
            value = re.sub(r"\s*!\s*.*$", "", value).strip()

            if key in ("synonym", "xref", "is_a", "alt_id", "subset",
                      "property_value", "consider", "intersection_of"):
                current.setdefault(key, []).append(value)
            else:
                current[key] = value

        if current is not None:
            yield current


def obo_extract_synonyms(term: dict[str, Any]) -> list[str]:
    """Pull synonym strings out of an OBO term dict, stripping the OBO scope tags."""
    out = []
    for s in term.get("synonym", []):
        # OBO synonyms look like: "Synonym name" EXACT [SOURCE:CODE]
        m = re.match(r'^"([^"]+)"', s)
        if m:
            out.append(m.group(1))
    return out


def obo_extract_xrefs(term: dict[str, Any]) -> list[str]:
    """Pull database cross-references from xref lines."""
    out = []
    for x in term.get("xref", []):
        # xref values look like: 'OMIM:168600' or 'MESH:D010300 "Parkinson Disease"'
        x = x.split(" ")[0].rstrip(",")
        if ":" in x:
            out.append(normalize_id(x))
    return out


def obo_extract_definition(term: dict[str, Any]) -> str:
    """Pull the definition string out of an OBO term, stripping citation."""
    raw = term.get("def", "")
    m = re.match(r'^"([^"]+)"', raw)
    return m.group(1) if m else raw


# ---------------------------------------------------------------------------
# Build layer — common RoPElement scaffolding
# ---------------------------------------------------------------------------
