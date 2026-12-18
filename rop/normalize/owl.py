"""OWL class records rebuilt from the raw layer (rop.raw, table owl_triples).

Produces the same records as rop.ingest._common.parse_owl_classes reads from
the RDF/XML file: one per named owl:Class, with id, iri, name, definition,
synonyms, shorthand and is_obsolete. Triples keep document order, so
multi-valued fields keep the file's order.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

RAW_TABLE = "owl_triples.parquet"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
OWL_CLASS = "http://www.w3.org/2002/07/owl#Class"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"
OBO = "http://purl.obolibrary.org/obo/"
OIO = "http://www.geneontology.org/formats/oboInOwl#"
OWL = "http://www.w3.org/2002/07/owl#"
SYNONYMS = [OIO + t for t in ("hasExactSynonym", "hasRelatedSynonym", "hasNarrowSynonym", "hasBroadSynonym")]


def classes_from_raw(raw_dir: Path) -> Iterator[dict[str, Any]]:
    import pyarrow.parquet as pq
    rows = pq.read_table(Path(raw_dir) / RAW_TABLE).to_pylist()
    classes, props = [], {}
    for r in rows:
        if r["predicate"] == RDF_TYPE and r["object"] == OWL_CLASS and not r["subject"].startswith("_:"):
            if r["subject"] not in props:
                classes.append(r["subject"])
                props[r["subject"]] = []
    for r in rows:
        if r["subject"] in props and r["object_kind"] == "literal" and r["lang"] in (None, "en"):
            props[r["subject"]].append((r["predicate"], (r["object"] or "").strip()))

    for iri in classes:
        p = props[iri]
        texts = lambda pred: [v for k, v in p if k == pred and v]  # noqa: E731
        ids = texts(OIO + "id")
        local = iri.rsplit("/", 1)[-1]
        term_id = ids[0] if ids else (local.replace("_", ":", 1) if "_" in local else local)
        labels = texts(RDFS + "label")
        dep = texts(OWL + "deprecated")
        yield {"id": term_id, "iri": iri, "name": labels[0] if labels else "",
               "definition": (texts(OBO + "IAO_0000115") or [None])[0],
               "synonyms": [v for s in SYNONYMS for v in texts(s)],
               "shorthand": (texts(OIO + "shorthand") or [None])[0],
               "is_obsolete": "true" if dep and dep[0].lower() == "true" else "false"}
