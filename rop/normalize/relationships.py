"""Relationships between RoP elements, as each authority published them.

Reads the raw layer (rop.raw) and the normalized element table, and writes one
row per published relationship whose two ends are both RoP elements. Nothing
is renamed, merged or reinterpreted:

  relationship   the source's own name: Athena relationship_id ('Answer of',
                 'Is a', 'Maps to'...), the OBO tag ('is_a', 'xref',
                 'relationship'), the OWL property IRI, or the CDISC column
                 ('Codelist Code')
  qualifier      the source's own sub-type where it has one: the relation in an
                 OBO 'relationship:' line (e.g. disease_has_location)
  annotations    the source's own annotations, verbatim (Mondo xref
                 {source="MONDO:equivalentTo"}; Athena validity dates)
  direction      as published; where a source publishes both directions
                 (Athena 'Answer of' and 'Has Answer'), both rows are kept

Resolution to rop_id is the only normalization step, and it is mechanical:
  Athena          concept_id -> the OMOP element with that concept
  OBO, OWL        the term id is the rop_id (HP:..., MONDO:..., DUO:...)
  CDISC           'CDISC:' + code
Relationships with an end outside RoP are not written; they are counted by
source, relationship and target prefix, and stay in the raw layer.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

COLUMNS = ("subject_rop_id, relationship, qualifier, object_rop_id, annotations, "
           "source, raw_snapshot, raw_table, raw_row")

OWL_DUO = "http://purl.obolibrary.org/obo/DUO_"


def build(elements: Path, raw: dict[str, Path], out: Path) -> dict:
    """elements: normalized elements.parquet; raw: source -> snapshot directory."""
    import duckdb
    con = duckdb.connect()
    con.execute(f"CREATE VIEW el AS SELECT rop_id FROM read_parquet('{elements}') WHERE rop_id IS NOT NULL")
    # One element per concept_id. A deprecated row can share its concept_id with an active one
    # (the concept's code changed, e.g. UCUM mosm/kg{H20} -> {H2O}): Athena's rows are about the
    # concept as it is now, so they go to the active element; the old code points to it through
    # replaced_by_rop_id. A concept with no active element keeps its relationships on its most
    # recently deprecated row (latest removed_in), the head of its replaced_by chain.
    cols = {r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{elements}')").fetchall()}
    active = "coalesce(is_active, true)" if "is_active" in cols else "true"
    removed = ("json_extract_string(metadata_, '$.deprecation.removed_in')"
               if "metadata_" in cols else "NULL")
    con.execute(f"""CREATE TABLE omop_all AS
                    SELECT metadata_variants[1].omop_concept_id::VARCHAR AS concept_id, rop_id,
                           {active} AS active, {removed} AS removed_in
                    FROM read_parquet('{elements}') WHERE source_authority = 'OMOP'""")
    shared = con.execute("""SELECT count(*) FROM (SELECT concept_id FROM omop_all
                            WHERE concept_id IS NOT NULL AND active GROUP BY 1 HAVING count(*) > 1)""").fetchone()[0]
    if shared:
        raise RuntimeError(f"{shared} OMOP concept_ids resolve to more than one active element")
    con.execute("""CREATE TABLE omop AS SELECT concept_id, rop_id FROM omop_all WHERE concept_id IS NOT NULL
                   QUALIFY row_number() OVER (PARTITION BY concept_id
                                              ORDER BY active DESC, removed_in DESC NULLS LAST, rop_id) = 1""")
    parts, report = [], {}

    def snap(name: str) -> tuple[Path, str]:
        d = raw[name]
        return d, json.loads((d / "raw_manifest.json").read_text())["snapshot"]

    if "athena" in raw:
        d, key = snap("athena")
        parts.append(f"""
          SELECT s.rop_id, r.relationship_id, NULL, o.rop_id,
                 json_object('valid_start_date', r.valid_start_date, 'valid_end_date', r.valid_end_date)::VARCHAR,
                 'Athena', '{key}', 'concept_relationship', NULL
          FROM read_parquet('{d}/concept_relationship.parquet') r
          JOIN omop s ON s.concept_id = r.concept_id_1
          JOIN omop o ON o.concept_id = r.concept_id_2
          WHERE coalesce(r.invalid_reason, '') = ''""")
        report["athena_invalid_relationships_not_used"] = con.execute(
            f"SELECT count(*) FROM read_parquet('{d}/concept_relationship.parquet') "
            f"WHERE coalesce(invalid_reason, '') <> ''").fetchone()[0]

    for name, source in (("hpo", "HPO"), ("mondo", "Mondo")):
        if name not in raw:
            continue
        d, key = snap(name)
        # value: '<target> {annotations} ! comment' (is_a, xref, union_of,
        #        disjoint_from, equivalent_to; an xref may add a quoted label:
        #        'MEDDRA:10022016 "Inguinal hernia"'), or
        #        '<relation> <target> {annotations} ! comment' ('relationship', and
        #        relational 'intersection_of'). Only those two tags take a relation;
        #        for the others the target is the first token.
        con.execute(f"""CREATE OR REPLACE TABLE obo_{name} AS
          WITH l AS (
            SELECT id, tag, _row, value,
                   string_split(trim(regexp_replace(regexp_replace(regexp_replace(value, '\\{{.*\\}}', ''),
                                                                 '\\s!.*$', ''), '\\s*"[^"]*"', '', 'g')), ' ') AS tok
            FROM read_parquet('{d}/obo_lines.parquet')
            WHERE stanza = 'Term' AND tag IN ('is_a', 'xref', 'relationship', 'intersection_of',
                                              'union_of', 'disjoint_from', 'equivalent_to'))
          SELECT id AS subject, tag, _row,
                 CASE WHEN tag IN ('relationship', 'intersection_of') AND len(tok) >= 2 THEN tok[1] END AS qualifier,
                 CASE WHEN tag IN ('relationship', 'intersection_of') AND len(tok) >= 2 THEN tok[2] ELSE tok[1] END
                   AS target,
                 nullif(regexp_extract(value, '(\\{{.*\\}})', 1), '') AS annotations
          FROM l""")
        parts.append(f"""
          SELECT subject, tag, qualifier, target, annotations, '{source}', '{key}', 'obo_lines', _row
          FROM obo_{name} WHERE subject IN (SELECT rop_id FROM el) AND target IN (SELECT rop_id FROM el)""")
        report[f"{name}_unresolved"] = dict(con.execute(f"""
          SELECT tag || ' -> ' || split_part(target, ':', 1), count(*) FROM obo_{name}
          WHERE subject IN (SELECT rop_id FROM el) AND target NOT IN (SELECT rop_id FROM el)
          GROUP BY 1 ORDER BY 2 DESC LIMIT 15""").fetchall())

    if "hp_umls" in raw:
        # SSSOM rows as published: subject_id, predicate_id, object_id; every other
        # column of the row goes to annotations. CURIE prefixes are the file's own
        # (umls:, HP:), so a row joins RoP only when both ends are RoP elements.
        d, key = snap("hp_umls")
        cols = [c for c in con.sql(f"SELECT * FROM read_parquet('{d}/mappings.parquet') LIMIT 0").columns
                if c not in ("subject_id", "predicate_id", "object_id", "_source_file", "_row")]
        ann = ("json_object(" + ", ".join(f"'{c}', \"{c}\"" for c in cols) + ")::VARCHAR") if cols else "NULL"
        con.execute(f"""CREATE OR REPLACE TABLE sssom_hp_umls AS
          SELECT subject_id, predicate_id, object_id, {ann} AS annotations, _row::INTEGER AS _row
          FROM read_parquet('{d}/mappings.parquet')""")
        parts.append(f"""
          SELECT subject_id, predicate_id, NULL, object_id, annotations, 'Monarch HP-UMLS', '{key}', 'mappings', _row
          FROM sssom_hp_umls WHERE subject_id IN (SELECT rop_id FROM el) AND object_id IN (SELECT rop_id FROM el)""")
        report["hp_umls_unresolved"] = dict(con.execute("""
          SELECT predicate_id || ' ' || split_part(subject_id, ':', 1) || ' -> ' || split_part(object_id, ':', 1),
                 count(*) FROM sssom_hp_umls
          WHERE NOT (subject_id IN (SELECT rop_id FROM el) AND object_id IN (SELECT rop_id FROM el))
          GROUP BY 1 ORDER BY 2 DESC LIMIT 15""").fetchall())

    if "duo" in raw and (raw["duo"] / "owl_triples.parquet").exists():
        d, key = snap("duo")
        parts.append(f"""
          SELECT replace(subject, '{OWL_DUO}', 'DUO:'), predicate, NULL, replace(object, '{OWL_DUO}', 'DUO:'),
                 NULL, 'DUO', '{key}', 'owl_triples', NULL
          FROM read_parquet('{d}/owl_triples.parquet')
          WHERE object_kind = 'iri'
            AND replace(subject, '{OWL_DUO}', 'DUO:') IN (SELECT rop_id FROM el)
            AND replace(object, '{OWL_DUO}', 'DUO:') IN (SELECT rop_id FROM el)""")

    if "cdisc" in raw:
        d, key = snap("cdisc")
        parts.append(f"""
          SELECT 'CDISC:' || "Code", 'Codelist Code', NULL, 'CDISC:' || "Codelist Code", NULL,
                 'CDISC', '{key}', 'sdtm_terminology', _row::INTEGER
          FROM read_parquet('{d}/sdtm_terminology.parquet')
          WHERE coalesce("Codelist Code", '') <> ''
            AND 'CDISC:' || "Code" IN (SELECT rop_id FROM el)
            AND 'CDISC:' || "Codelist Code" IN (SELECT rop_id FROM el)""")

    union = " UNION ALL ".join(f"SELECT * FROM ({p})" for p in parts)
    con.execute(f"""CREATE TABLE rel AS SELECT * FROM (
        SELECT * FROM ({union})) t ({COLUMNS})""")
    con.execute(f"COPY (SELECT * FROM rel ORDER BY source, relationship, subject_rop_id) TO '{out}' "
                f"(FORMAT parquet, COMPRESSION zstd)")
    report["rows"] = con.execute("SELECT count(*) FROM rel").fetchone()[0]
    report["by_source_relationship"] = {f"{s} | {r}": n for s, r, n in con.execute(
        "SELECT source, relationship, count(*) FROM rel GROUP BY 1, 2 ORDER BY 3 DESC").fetchall()}
    report["dangling"] = con.execute(
        "SELECT count(*) FROM rel WHERE subject_rop_id NOT IN (SELECT rop_id FROM el) "
        "OR object_rop_id NOT IN (SELECT rop_id FROM el)").fetchone()[0]
    logger.info("relationships: %d rows -> %s", report["rows"], out)
    return report
