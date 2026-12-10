#!/usr/bin/env python3
"""Per-source profile of a RoP release: how heterogeneous are the elements?

For each source authority (and the largest OMOP vocabularies separately):

  fill.csv        share of rows where each column is populated
  text.csv        length and form of item/description (definitions, questions,
                  code-like names, encoding defects)
  categories.csv  value counts of item_type, cardinality, curation_status,
                  unit_vocabulary
  metadata.csv    share of rows where each metadata_variants field is populated

Usage:
    python scripts/profile_sources.py --elements elements.parquet --out output/source_profile
"""
from __future__ import annotations

import argparse
from pathlib import Path

import duckdb

TOP_OMOP_VOCABS = 6


def group_expr() -> str:
    return """CASE
        WHEN source_authority = 'DataTecnica-boutique' THEN 'Boutique'
        WHEN source_authority LIKE 'AMP%' THEN 'AMP'
        ELSE source_authority END"""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--elements", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect(":memory:")
    con.execute("SET enable_progress_bar = false")
    con.read_parquet(args.elements).create_view("raw")
    con.execute(f"""
        CREATE TABLE e AS
        SELECT *, {group_expr()} AS src,
               metadata_variants[1].omop_vocabulary_id AS vocab
        FROM raw
    """)
    top = [r[0] for r in con.execute(f"""
        SELECT vocab FROM e WHERE src = 'OMOP' GROUP BY vocab
        ORDER BY count(*) DESC LIMIT {TOP_OMOP_VOCABS}""").fetchall()]
    vocab_list = ", ".join("'" + v.replace("'", "''") + "'" for v in top)
    # Each row counted once per group it belongs to: its source, and for the
    # largest OMOP vocabularies also "OMOP · <vocab>".
    con.execute(f"""
        CREATE TABLE g AS
        SELECT src AS grp, * FROM e
        UNION ALL
        SELECT 'OMOP · ' || vocab AS grp, * FROM e WHERE src = 'OMOP' AND vocab IN ({vocab_list})
    """)

    def filled(col: str, kind: str) -> str:
        if kind == "text":
            return f"avg(({col} IS NOT NULL AND trim({col}) <> '' AND {col} <> 'None')::INT)"
        if kind == "list":
            return f"avg((coalesce(len({col}), 0) > 0)::INT)"
        return f"avg(({col} IS NOT NULL)::INT)"

    cols = [("source_code", "text"), ("item", "text"), ("description", "text"),
            ("item_type", "text"), ("values", "text"), ("unit_of_measure", "text"),
            ("plausible_min", "num"), ("plausible_max", "num"), ("alternate_names", "text"),
            ("canonical_concept_id", "num"), ("member_of_collections", "list"),
            ("alternate_codes", "list"), ("metadata_", "text"), ("metadata_variants", "list"),
            ("source_url", "text"), ("rop_id", "text")]
    sel = ",\n".join(f"round(100 * {filled(c, k)}, 1) AS \"{c}\"" for c, k in cols)
    con.execute(f"""
        COPY (SELECT grp AS source, count(*) AS rows, {sel}
              FROM g GROUP BY grp ORDER BY rows DESC)
        TO '{out / "fill.csv"}' (HEADER)""")

    con.execute(f"""
        COPY (SELECT grp AS source, count(*) AS rows,
            median(length(description))                                   AS desc_chars_median,
            quantile_cont(length(description), 0.9)                       AS desc_chars_p90,
            median(len(string_split(trim(description), ' ')))             AS desc_words_median,
            median(length(item))                                          AS item_chars_median,
            round(100 * avg((lower(trim(item)) = lower(trim(description)))::INT), 1) AS pct_item_eq_desc,
            round(100 * avg((len(string_split(trim(description), ' ')) >= 8
                             AND trim(description) LIKE '%.')::INT), 1)  AS pct_definition_like,
            round(100 * avg((description LIKE '%?%')::INT), 1)            AS pct_question,
            round(100 * avg((item IS NOT NULL AND item NOT LIKE '% %'
                             AND regexp_matches(item, '[a-z][A-Z]|_|[0-9]'))::INT), 1) AS pct_item_code_like,
            round(100 * avg((description LIKE '%' || chr(65533) || '%')::INT), 2) AS pct_replacement_char,
            round(100 * avg((description LIKE '%' || chr(10) || '%')::INT), 2) AS pct_newline,
            round(100 * avg((regexp_matches(description, '\\[[^]]*\\]\\([^)]*\\)|`'))::INT), 2) AS pct_markdown,
            round(100 * avg((source_row_count > 1)::INT), 1)              AS pct_merged_rows
        FROM g GROUP BY grp ORDER BY rows DESC)
        TO '{out / "text.csv"}' (HEADER)""")

    con.execute(f"""
        COPY (
            SELECT grp AS source, 'item_type' AS field, coalesce(item_type, '∅') AS value, count(*) AS n FROM g GROUP BY ALL
            UNION ALL SELECT grp, 'cardinality', coalesce(cardinality, '∅'), count(*) FROM g GROUP BY ALL
            UNION ALL SELECT grp, 'curation_status', coalesce(curation_status, '∅'), count(*) FROM g GROUP BY ALL
            UNION ALL SELECT grp, 'unit_vocabulary', coalesce(unit_vocabulary, '∅'), count(*) FROM g GROUP BY ALL
            ORDER BY source, field, n DESC)
        TO '{out / "categories.csv"}' (HEADER)""")

    # Field names of the metadata_variants struct, parsed from its type string
    # (top-level commas only; nested types such as VARCHAR[] contain none).
    typ = con.execute("SELECT typeof(metadata_variants) FROM e LIMIT 1").fetchall()[0][0]
    inner = typ[typ.index("STRUCT(") + 7: typ.rindex(")")]
    fields, depth, cur = [], 0, ""
    for ch in inner:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            fields.append(cur.strip().split(" ")[0]); cur = ""
        else:
            cur += ch
    fields.append(cur.strip().split(" ")[0])
    # First variant only: within-source dedup keeps one metadata_ per merged row.
    msel = ",\n".join(
        f"round(100 * avg((metadata_variants[1].{f} IS NOT NULL)::INT), 1) AS \"{f}\"" for f in fields)
    con.execute(f"""
        COPY (SELECT grp AS source, count(*) AS rows, {msel}
              FROM g GROUP BY grp ORDER BY rows DESC)
        TO '{out / "metadata.csv"}' (HEADER)""")
    print(f"Wrote fill.csv, text.csv, categories.csv, metadata.csv to {out}")


if __name__ == "__main__":
    main()
