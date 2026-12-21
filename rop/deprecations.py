"""Elements of the previous release that this release no longer has, carried as deprecated rows.

GOVERNANCE.md §4.2: published references must keep resolving. An element that
was in the previous release but is not in this one (by rop_id) is kept, with
  is_active          false
  curation_status    'deprecated'
  replaced_by_rop_id the element that replaces it, when the source names one
                     that is in this release
  metadata_          {"deprecation": {...}}: why, from what evidence, since when

Why it left is read from the raw layer of this release, never guessed:
  OMOP          CONCEPT invalid_reason / valid_end_date / standard_concept;
                replacements from 'Concept replaced by', then 'Maps to'
  HPO, Mondo    is_obsolete, replaced_by, consider and the obsolescence reason
                (IAO:0000231) and tracker (IAO:0000233) of the OBO stanza
  NINDS-CDE     whether the CDE ID is still in the export
  CDISC         whether the code is still in the terminology
Rows that were already deprecated in the previous release (is_active false) are
copied as they are: their deprecation block (reason, last_release, removed_in,
replacements) is history and is not re-derived. Previous rows are matched by
their stored rop_id when the previous release has is_active (v2026.12 on);
older releases have it computed with ROP_ID_SQL (v2026.08 stored a UUID as
rop_id on its project rows, a different identifier).

Rows that were errors in the previous release (a NINDS code that is not a CDE
ID, a code with U+FFFD, a malformed DUO id) get reason 'error_in_previous_release'
and point to the corrected element when one exists.

Reasons:
  deprecated_at_source       the source marks it deprecated (OMOP 'D')
  replaced_at_source         the source marks it replaced (OMOP 'U'; OBO alt_id of another term)
  obsolete_at_source         is_obsolete in the OBO file
  no_longer_standard         still valid in OMOP but no longer a standard concept
  absent_from_source         not in this release's input at all
  vocabulary_not_in_download OMOP vocabulary not requested in this release's Athena download
  collection_renamed         project item whose collection was renamed (rop_id is collection:item)
  error_in_previous_release  the previous row was a parsing error
  filtered_by_rop            still in the source and valid; RoP dropped it
"""
from __future__ import annotations

import json
import logging
import re
from collections import Counter
from pathlib import Path

from rop.identifiers import ROP_ID_SQL

log = logging.getLogger(__name__)

REPLACEMENT_RELATIONSHIPS = ("Concept replaced by", "Maps to")  # in order of preference
FFFD = "�"


def _error_kind(authority: str, code: str) -> str | None:
    if FFFD in code:
        return "replacement character (U+FFFD) in the code"
    if authority == "NINDS-CDE" and not re.fullmatch(r"C\d+", code):
        return "NINDS code is not a CDE ID (a broken CSV row)"
    if authority == "DUO" and not re.fullmatch(r"DUO:\d{7}", code):
        return "malformed DUO identifier"
    return None


def build(elements: Path, previous: Path, raw_dirs: dict[str, Path], out: Path,
          removed_in: str, last_release: str) -> dict:
    """Write elements + deprecated rows to `out`; return a report.

    `elements` is this release's table (every row active); `previous` the
    previous release's elements.parquet; `raw_dirs` source name -> raw snapshot
    directory of this release.
    """
    import duckdb

    con = duckdb.connect()
    con.execute(f"CREATE VIEW cur AS SELECT * FROM read_parquet('{elements}')")
    cols = con.execute("DESCRIBE cur").fetchall()
    mv_type = dict((c[0], c[1]) for c in cols)["metadata_variants"]
    prev_cols = [c[0] for c in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{previous}')").fetchall()]
    # Releases built with deprecated rows (v2026.12 on) store the rop_id of every row: use it.
    # Before that the column held a UUID on project rows only (v2026.08), so it is computed.
    prev_has_active = "is_active" in prev_cols
    prid = f"coalesce(rop_id, {ROP_ID_SQL})" if prev_has_active else ROP_ID_SQL
    was_deprecated = "NOT coalesce(p.is_active, true)" if prev_has_active else "false"
    # Previous rows that are not in this release, first row per rop_id.
    con.execute(f"""
        CREATE TABLE gone AS
        SELECT * EXCLUDE (rn) FROM (
          SELECT p.* EXCLUDE (rop_id, metadata_variants),
                 CAST(p.metadata_variants AS {mv_type}) AS metadata_variants,
                 p.prid AS rop_id, {was_deprecated} AS was_deprecated,
                 row_number() OVER (PARTITION BY p.prid ORDER BY p.file_row_number) AS rn
          FROM (SELECT *, {prid} AS prid FROM read_parquet('{previous}', file_row_number=true)) p
          WHERE p.prid IS NOT NULL AND p.prid NOT IN (SELECT rop_id FROM cur WHERE rop_id IS NOT NULL)
        ) WHERE rn = 1""")
    n_prev_null = con.execute(f"SELECT count(*) FROM (SELECT {prid} AS r FROM read_parquet('{previous}')) "
                              "WHERE r IS NULL").fetchone()[0]
    # Already deprecated in the previous release: copied as they are, not re-derived.
    n_carried = con.execute("SELECT count(*) FROM gone WHERE was_deprecated").fetchone()[0]
    rows = con.execute("SELECT rop_id, source_authority, source_code, metadata_variants[1].omop_vocabulary_id, "
                       "metadata_ FROM gone WHERE NOT was_deprecated ORDER BY file_row_number").fetchall()
    log.info("%d elements of %s are not in %s; %d rows already deprecated in %s are kept as they are "
             "(%d previous rows without a rop_id ignored)",
             len(rows), last_release, removed_in, n_carried, last_release, n_prev_null)
    active = {r[0] for r in con.execute("SELECT rop_id FROM cur").fetchall()}
    info: dict[str, dict] = {}

    # ---- OMOP: CONCEPT status and replacement relationships
    omop = [(r[0], r[2], r[3]) for r in rows if r[1] == "OMOP"]
    if omop and "athena" in raw_dirs:
        ad = raw_dirs["athena"]
        con.execute("CREATE TEMP TABLE og (rop_id VARCHAR, code VARCHAR, vocab VARCHAR)")
        con.executemany("INSERT INTO og VALUES (?, ?, ?)", omop)
        con.execute(f"""CREATE TEMP TABLE oc AS SELECT og.rop_id, c.concept_id, c.standard_concept,
                        c.invalid_reason, c.valid_end_date
                        FROM og LEFT JOIN read_parquet('{ad}/concept.parquet') c
                        ON c.concept_code = og.code AND c.vocabulary_id = og.vocab""")
        vocabs = {v for (v,) in con.execute(f"SELECT vocabulary_id FROM read_parquet('{ad}/vocabulary.parquet')")
                  .fetchall()}
        vocab_of = {r_: v_ for r_, _, v_ in omop}
        for rid, cid, std, inv, end in con.execute("SELECT * FROM oc").fetchall():
            if cid is None and vocab_of.get(rid) not in vocabs:
                reason = "vocabulary_not_in_download"
            elif cid is None:
                reason = "absent_from_source"
            elif inv == "D":
                reason = "deprecated_at_source"
            elif inv == "U":
                reason = "replaced_at_source"
            elif std != "S":
                reason = "no_longer_standard"
            else:
                reason = "filtered_by_rop"
            ev = {"source": "Athena CONCEPT"}
            if cid is not None:
                ev.update(concept_id=cid, standard_concept=std, invalid_reason=inv, valid_end_date=end)
            info[rid] = {"reason": reason, "source_evidence": ev, "replaced_by": [], "replacement_relationship": None}
        repl = con.execute(f"""
            SELECT oc.rop_id, r.relationship_id, 'OMOP:' || t.vocabulary_id || ':' || t.concept_code
            FROM oc JOIN read_parquet('{ad}/concept_relationship.parquet') r ON r.concept_id_1 = oc.concept_id
            JOIN read_parquet('{ad}/concept.parquet') t ON t.concept_id = r.concept_id_2
            WHERE r.relationship_id IN {REPLACEMENT_RELATIONSHIPS}
              AND coalesce(r.invalid_reason, '') = '' AND r.concept_id_1 <> r.concept_id_2
            ORDER BY 1, CASE r.relationship_id WHEN 'Concept replaced by' THEN 0 ELSE 1 END, 3""").fetchall()
        _add_replacements(info, repl, active)

    # ---- HPO, Mondo: the OBO stanza
    for src, auth in (("hpo", "HPO"), ("mondo", "Mondo")):
        ids = [r[0] for r in rows if r[1] == auth]
        if not ids or src not in raw_dirs:
            continue
        con.execute("CREATE OR REPLACE TEMP TABLE ids (id VARCHAR)")
        con.executemany("INSERT INTO ids VALUES (?)", [(i,) for i in ids])
        lines = con.execute(f"""SELECT id, tag, value FROM read_parquet('{raw_dirs[src]}/obo_lines.parquet')
                                WHERE stanza = 'Term' AND id IN (SELECT id FROM ids)
                                AND tag IN ('is_obsolete', 'replaced_by', 'consider', 'property_value', 'name')
                                ORDER BY _row::BIGINT""").fetchall()  # raw columns are strings: sort as numbers, in file order
        # A term merged into another has no stanza of its own: its id is an alt_id of the kept term.
        merged_into = dict(con.execute(f"""SELECT trim(value), id FROM read_parquet('{raw_dirs[src]}/obo_lines.parquet')
                                          WHERE stanza = 'Term' AND tag = 'alt_id'
                                          AND trim(value) IN (SELECT id FROM ids)""").fetchall())
        stanza: dict[str, dict] = {}
        for i, tag, value in lines:
            s = stanza.setdefault(i, {"replaced_by": [], "consider": []})
            if tag == "is_obsolete":
                s["is_obsolete"] = (value or "").strip() == "true"
            elif tag in ("replaced_by", "consider"):
                parts = (value or "").split()
                if parts:  # a blank replaced_by / consider line names nothing
                    s[tag].append(parts[0])
            elif tag == "name":
                s["name"] = value
            elif tag == "property_value" and value:
                m = re.match(r"(IAO:0000231|IAO:0000233|IAO:0100001)\s+(\S+)", value)
                if m:
                    key = {"IAO:0000231": "obsolescence_reason", "IAO:0000233": "tracker",
                           "IAO:0100001": "replaced_by"}[m.group(1)]
                    v = m.group(2).strip('"')
                    if key == "replaced_by":
                        s["replaced_by"].append(v)
                    else:
                        s[key] = v
        for i in ids:
            s = stanza.get(i)
            if s is None and i in merged_into:
                info[i] = {"reason": "replaced_at_source",
                           "source_evidence": {"source": f"{auth} OBO", "alt_id_of": merged_into[i]},
                           "replaced_by": [], "replacement_relationship": None}
                _add_replacements(info, [(i, "merged_into", merged_into[i])], active)
                continue
            if s is None:
                info[i] = {"reason": "absent_from_source", "source_evidence": {"source": f"{auth} OBO"},
                           "replaced_by": [], "replacement_relationship": None}
                continue
            ev = {"source": f"{auth} OBO", **{k: v for k, v in s.items() if v and k != "replaced_by"}}
            info[i] = {"reason": "obsolete_at_source" if s.get("is_obsolete") else "filtered_by_rop",
                       "source_evidence": ev, "replaced_by": [], "replacement_relationship": None}
            _add_replacements(info, [(i, "replaced_by", t) for t in dict.fromkeys(s["replaced_by"])], active)

    # ---- NINDS, CDISC: still in the input?
    for src, auth, table, col in (("ninds_cde", "NINDS-CDE", "cde_details", "CDE ID"),
                                  ("cdisc", "CDISC", "sdtm_terminology", "Code")):
        codes = [(r[0], r[2]) for r in rows if r[1] == auth]
        if not codes or src not in raw_dirs:
            continue
        present = {c for (c,) in con.execute(
            f"SELECT DISTINCT trim(\"{col}\") FROM read_parquet('{raw_dirs[src]}/{table}.parquet')").fetchall()}
        for rid, code in codes:
            info[rid] = {"reason": "filtered_by_rop" if code in present else "absent_from_source",
                         "source_evidence": {"source": f"{auth} {table}", "code_in_input": code in present},
                         "replaced_by": [], "replacement_relationship": None}

    # ---- project items: same item, collection renamed (rop/normalize/boutique.py)
    from rop.normalize.boutique import SOURCE_TO_COLLECTION
    renamed = {old: new for old, new in SOURCE_TO_COLLECTION.items() if old != new}
    prev_coll = {r_: c_ for r_, c_ in con.execute("SELECT rop_id, member_of_collections FROM gone").fetchall()}
    for rid, auth, code, *_ in rows:
        if auth not in ("DataTecnica-boutique", "AMP (SysBio FAIRplex)"):
            continue
        old = rid.split(":", 1)[0]
        target = f"{renamed[old]}:{code}" if old in renamed else None
        if target in active:
            info[rid] = {"reason": "collection_renamed",
                         "source_evidence": {"previous_collections": prev_coll.get(rid), "renamed_to": renamed[old]},
                         "replaced_by": [target], "replacement_relationship": "same item, collection renamed"}

    # ---- errors of the previous release (override the reasons above)
    by_auth: dict[str, list[tuple[str, str]]] = {}
    cur_codes = con.execute("SELECT source_authority, source_code, rop_id FROM cur WHERE source_authority IN "
                            "('PhenX', 'DUO', 'NINDS-CDE')").fetchall()
    for a_, c_, r_ in cur_codes:
        by_auth.setdefault(a_, []).append((c_, r_))
    for rid, auth, code, _, _ in rows:
        kind = _error_kind(auth, code or "")
        if not kind:
            continue
        target = None
        if FFFD in code:
            pat = re.compile("^" + ".{1,3}".join(re.escape(p) for p in code.split(FFFD)) + "$")
            hits = [r_ for c_, r_ in by_auth.get(auth, []) if pat.match(c_ or "")]
            target = hits[0] if len(hits) == 1 else None
        elif auth == "DUO":
            m = re.fullmatch(r"DUO:0*(\d+)", code)
            cand = f"DUO:{int(m.group(1)):07d}" if m else None
            target = cand if cand in active else None
        info[rid] = {"reason": "error_in_previous_release", "source_evidence": {"error": kind},
                     "replaced_by": [target] if target else [],
                     "replacement_relationship": "corrected element" if target else None}

    # ---- anything left: no evidence read for this source
    for rid, auth, *_ in rows:
        info.setdefault(rid, {"reason": "absent_from_source", "source_evidence": {"source": auth, "checked": False},
                              "replaced_by": [], "replacement_relationship": None})

    # ---- write: current rows active, deprecated rows appended
    meta = []
    for rid, auth, code, _, old_meta in rows:
        d = info[rid]
        try:
            m = json.loads(old_meta) if old_meta else {}
        except json.JSONDecodeError:
            m = {"previous_metadata": old_meta}
        if not isinstance(m, dict):
            m = {"previous_metadata": m}
        m["deprecation"] = {"reason": d["reason"], "last_release": last_release, "removed_in": removed_in,
                            "replaced_by": d["replaced_by"],
                            "replacement_relationship": d["replacement_relationship"],
                            "source_evidence": d["source_evidence"]}
        meta.append((rid, json.dumps(m, ensure_ascii=False, default=str),
                     d["replaced_by"][0] if d["replaced_by"] else None))
    con.execute("CREATE TEMP TABLE dm (rop_id VARCHAR, metadata_ VARCHAR, replaced_by_rop_id VARCHAR)")
    if meta:
        con.executemany("INSERT INTO dm VALUES (?, ?, ?)", meta)
    # Rows deprecated earlier keep their metadata_ and replaced_by_rop_id.
    old_repl = "g.replaced_by_rop_id" if prev_has_active else "CAST(NULL AS VARCHAR)"
    if n_carried:
        n_stale = con.execute(f"SELECT count(*) FROM gone g WHERE g.was_deprecated AND {old_repl} IS NOT NULL "
                              f"AND {old_repl} NOT IN (SELECT rop_id FROM cur WHERE rop_id IS NOT NULL)").fetchone()[0]
        if n_stale:
            log.warning("%d rows deprecated earlier point to a replacement that is no longer active; kept as is",
                        n_stale)
    names = [c[0] for c in cols]
    sel_cur = ", ".join(f'"{c}"' for c in names)
    # Previous rows are brought to the element schema as in the carryover stage: v2026.08 left
    # item, cardinality and alternate_codes NULL on some project rows. A column added since the
    # previous release is NULL on its deprecated rows.
    sel_dep = ", ".join({"metadata_": "CASE WHEN g.was_deprecated THEN g.metadata_ ELSE dm.metadata_ END",
                         "curation_status": "'deprecated'",
                         "rop_id": "g.rop_id",
                         "item": "coalesce(g.item, g.source_code)",
                         "cardinality": "coalesce(g.cardinality, 'single')",
                         "alternate_codes": "coalesce(g.alternate_codes, []::STRUCT(vocabulary VARCHAR, code VARCHAR)[])",
                         }.get(c, f'g."{c}"' if c in prev_cols else f"CAST(NULL AS {t})")
                        for c, t in ((c[0], c[1]) for c in cols))
    con.execute(f"""COPY (SELECT * EXCLUDE (_part, _ord) FROM (
        SELECT {sel_cur}, true AS is_active, CAST(NULL AS VARCHAR) AS replaced_by_rop_id,
               0 AS _part, file_row_number AS _ord
        FROM read_parquet('{elements}', file_row_number=true)
        UNION ALL
        SELECT {sel_dep}, false AS is_active,
               CASE WHEN g.was_deprecated THEN {old_repl} ELSE dm.replaced_by_rop_id END,
               1 AS _part, g.file_row_number AS _ord
        FROM gone g LEFT JOIN dm USING (rop_id)
        WHERE g.was_deprecated OR dm.rop_id IS NOT NULL
    ) ORDER BY _part, _ord) TO '{out}' (FORMAT PARQUET)""")
    reasons = Counter((auth, info[rid]["reason"]) for rid, auth, *_ in rows)
    with_repl = Counter(auth for rid, auth, *_ in rows if info[rid]["replaced_by"])
    return {"deprecated": len(rows), "kept_from_previous": n_carried, "previous_rows_without_rop_id": n_prev_null,
            "by_source_reason": {f"{a}: {r}": n for (a, r), n in sorted(reasons.items())},
            "with_replacement": dict(with_repl)}


def _add_replacements(info: dict, triples, active: set[str]) -> None:
    """triples: (deprecated rop_id, relationship, target rop_id), best first; keep targets in this release."""
    for rid, rel, target in triples:
        d = info.get(rid)
        if d is None or target not in active or target in d["replaced_by"]:
            continue
        if d["replacement_relationship"] not in (None, rel):
            continue  # a better relationship already gave targets
        d["replaced_by"].append(target)
        d["replacement_relationship"] = rel
