"""rop_id: a release identifier built from the source's own accession.

Stable across releases as long as the source keeps its code, readable, and
unique by construction (it encodes the dedup key):

  OMOP                    OMOP:<vocabulary_id>:<concept_code>   OMOP:LOINC:8480-6
  HPO, Mondo, DUO, BIDS   the code, already a CURIE             HP:0001250
  other open sources      <prefix>:<code>                       NINDS:C00001, PhenX:PX010101_Age
  project collections     <collection>:<item>                   NACC:participant_id, AMP-PD:moca_total_score

The minted public accession of SPEC §2.1 (RoP:NNNNNNN, rop_accession) is a
separate, later step that needs a registry; rop_id is what a release can
derive on its own.
"""
from __future__ import annotations

CURIE_SOURCES = ("HPO", "Mondo", "DUO", "BIDS")
PREFIX = {"NINDS-CDE": "NINDS", "CDISC": "CDISC", "PhenX": "PhenX", "DICOM": "DICOM",
          "LOINC": "LOINC", "OMIM": "OMIM", "NACC": "NACC"}
PROJECT_SOURCES = ("DataTecnica-boutique", "AMP (SysBio FAIRplex)")


def rop_id(source_authority: str, source_code: str | None, *,
           omop_vocabulary: str | None = None, collection: str | None = None) -> str | None:
    if not source_code:
        return None
    if source_authority == "OMOP":
        return f"OMOP:{omop_vocabulary}:{source_code}" if omop_vocabulary else None
    if source_authority in PROJECT_SOURCES:
        return f"{collection}:{source_code}" if collection else None
    if source_authority in CURIE_SOURCES:
        return source_code
    return f"{PREFIX.get(source_authority, source_authority)}:{source_code}"


# The same rule over the release table (DuckDB), for the merge stage.
ROP_ID_SQL = f"""
CASE
  WHEN source_code IS NULL THEN NULL
  WHEN source_authority = 'OMOP' THEN 'OMOP:' || metadata_variants[1].omop_vocabulary_id || ':' || source_code
  WHEN source_authority IN {PROJECT_SOURCES} THEN member_of_collections[1] || ':' || source_code
  WHEN source_authority IN {CURIE_SOURCES} THEN source_code
  {" ".join(f"WHEN source_authority = '{k}' THEN '{v}:' || source_code" for k, v in PREFIX.items())}
  ELSE source_authority || ':' || source_code
END
"""
