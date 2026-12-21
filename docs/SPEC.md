# RoP Specification

**Version**: 1.0-draft
**Status**: Working draft. Updated 2026-12-18 to match the code and the v2026.12 release candidate (run9).
**Target audience**: implementers, reviewers, downstream consumers

## 1. Scope

This document specifies the structure, semantics, and operational requirements of the RoP (Biomedical Reference of Parameters) interoperability contract. It is intended to be sufficient for an independent implementation of a RoP-compliant data store and validation layer, separate from The Forge.

Two things are described side by side:

- the **element model** (`RoPElement` in `rop/schema.py`), which is the full set of columns RoP defines;
- the **released table** (`elements.parquet` in a release bundle), which ships a subset of those columns plus a few release-only ones.

Where a column or rule is defined but not yet produced by the release pipeline, this document says "planned".

### 1.1 What this specification defines

- The schema of a RoP element row, and which columns a release ships
- The release identifier (`rop_id`) and how elements are deprecated
- The 13 anchor themes (15 JSON files, 224 anchors) and their conditional-required validation rules
- The files of a distributable RoP bundle (Parquet, NumPy, FAISS, manifest)
- The provenance, versioning, and deprecation policies
- The semantics of cross-source-authority equivalence claims (planned)

### 1.2 What this specification does not define

- The internal architecture of The Forge or any other governance implementation
- Specific embedding model choices (the reference model is noted but not mandatory)
- Database vendor or storage backend. The release is built with DuckDB and Parquet; `migrations/001_rop_extension.sql` is a Postgres schema for the element model.

## 2. Element Row Structure

A RoP element extends the standard Forge `elements` table with a documented set of additional columns. The "Shipped" column in the tables below says whether the column is in the released `elements.parquet` (v2026.12).

### 2.0 Released columns (v2026.12)

`elements.parquet` has these columns, in this order:

```
source_authority, source_code, item, description, item_type, unit_of_measure,
unit_vocabulary, plausible_min, plausible_max, cardinality, values,
source_version, source_url, source_retrieved_date, canonical_concept_id,
curation_status, alternate_names, member_of_collections, metadata_variants,
source_row_count, alternate_codes, metadata_, rop_id, is_active,
replaced_by_rop_id
```

Three of them are release-only (not fields of `RoPElement`):

| Column | Description |
|--------|-------------|
| `rop_id` | Release identifier (see §2.1) |
| `metadata_variants` | List of the `metadata_` of each source row merged into this element, in input order. Holds source-specific fields such as `omop_concept_id`, `omop_vocabulary_id` and cross-references (`*_xrefs`) |
| `source_row_count` | Number of source rows merged into this element. Rows are merged on (source authority, OMOP vocabulary, source code) |

Fields of `RoPElement` that are not shipped: `id`, `rop_accession`, `content_hash`, `schema_id`, `collection`, `value_set_ref`, `priority`, `sort_order`, `numeric_precision`, `missing_value_convention`, `curator`, `curation_date`, `match_confidence`, `equivalent_rop_ids`, `search_text`, `embedding`, `created_at`, `updated_at`.

Active rows come first. Deprecated rows (§2.6.1) are appended after them.

### 2.1 Identity columns

| Column | Type | Required | Shipped | Description |
|--------|------|----------|---------|-------------|
| `rop_id` | str | yes (release) | yes | Release identifier, derived from the source's own accession (see below) |
| `id` | UUID | database only | no | Database primary key, stable, never recycled |
| `rop_accession` | str(20) | no | no (planned) | Public minted identifier, format `RoP:NNNNNNN`, never recycled. Needs a registry; planned |
| `content_hash` | char(64) | no | no (planned) | SHA-256 of canonicalized content payload (see §6) |
| `schema_id` | UUID | database only | no | FK to `schemas` table; for RoP rows, points to the canonical RoP schema record |

`rop_id` is defined in `rop/identifiers.py`:

| Source | Format | Example |
|--------|--------|---------|
| OMOP | `OMOP:<vocabulary_id>:<concept_code>` | `OMOP:LOINC:8480-6` |
| HPO, Mondo, DUO, BIDS | the code, already a CURIE | `HP:0001250` |
| other open sources | `<prefix>:<code>` | `NINDS:C00001`, `PhenX:PX010101_Age` |
| project collections (DataTecnica-boutique, AMP) | `<collection>:<item>` | `NACC:participant_id`, `AMP-PD:moca_total_score` |

`rop_id` is stable across releases as long as the source keeps its code. It is unique by construction, because it encodes the merge key. A release can compute it without a registry. The minted `rop_accession` is a separate, later step (planned).

### 2.2 Standard CDE columns (inherited from Forge schema)

| Column | Type | Required | Shipped | Description |
|--------|------|----------|---------|-------------|
| `item` | str(255) | yes | yes | Human-readable name |
| `description` | text | yes | yes | Definition of the concept |
| `collection` | str(255) | no | no | Category within the schema (e.g., "Demographics", "Cognitive Assessments") |
| `item_type` | str(50) | no | yes | One of: `numeric`, `string`, `date`, `enum`, `binary` |
| `values` | text | no | yes | Inline pipe-delimited permitted values, or range expression |
| `value_set_ref` | text | no | no | Reference to a versioned ValueSet, format `<uuid>@<version>` |
| `alternate_names` | text | no | yes | Pipe-separated synonyms |
| `priority` | str(50) | no | no | Validation priority; supports conditional-required syntax (see §4) |
| `sort_order` | int | no | no | Display order |
| `is_active` | bool | yes | yes | `false` for deprecated rows (§2.6.1), `true` otherwise |
| `metadata_` | JSON | no | yes (JSON string) | Free-form extension; source-specific fields live here. Deprecated rows carry `metadata_.deprecation` |
| `created_at`, `updated_at` | timestamp | database only | no | Audit timestamps |

Note on AMP rows: AMP (SysBio FAIRplex) `alternate_names` hold names of the OMOP concepts the rows were mapped to. Exclude them when evaluating retrieval.

### 2.2.1 Quantitative semantics columns (added v2026.04)

These columns close the four critical harmonization gaps identified during the boutique CDE review (HARMONIZATION_ISSUES.md §1–§4). All are optional at the field level; conditional-required rules apply (see below).

| Column | Type | Required | Shipped | Description |
|--------|------|----------|---------|-------------|
| `unit_of_measure` | str(64) | conditional* | yes | UCUM-preferred unit string. Required when `item_type=numeric` AND (`plausible_min` OR `plausible_max`) is populated |
| `unit_vocabulary` | str(20) | no | yes | One of: `UCUM`, `SNOMED-units`, `free-text` |
| `plausible_min` | float | no | yes | Plausibility lower bound for outlier and unit-error detection. **Not** a clinical reference range |
| `plausible_max` | float | no | yes | Plausibility upper bound. Must be ≥ `plausible_min` when both populated |
| `numeric_precision` | smallint | no | no | Decimal places (0–20) for numeric item_types. Ignored on non-numeric (warning) |
| `cardinality` | str(16) | yes (default `single`) | yes | One of: `single`, `multiple`, `unbounded` |
| `missing_value_convention` | str(64) | no | no | Sentinel for missing data (default `null`). Numeric sentinels (`-9`, `-99`, `999`) prohibited in conformant data |

**Conventions:**

- **Plausibility is not reference range.** A plausibility bound flags clear data errors and unit mis-specification (age = 250 years, glucose = 50000 mg/dL). Clinical reference ranges are policy-, locality-, sex-, and ancestry-specific and are out of RoP's scope; downstream consumers apply them at analysis time.
- **Unit-of-measure attribution rule.** A numeric CDE may be unitless (a count). Once `plausible_min` or `plausible_max` is populated, the bounds are unit-bearing and `unit_of_measure` becomes required. Without this attribution rule, a downstream consumer cannot interpret the bounds.
- **Cardinality and the canonical delimiter.** RoP enforces pipe (`|`) as the canonical delimiter for multi-valued CDEs. Source data using comma, semicolon, or whitespace delimiters is normalized at ingest time. Validation emits an INFO-level advisory when `cardinality=multiple/unbounded` but the `values` column shows non-pipe delimiters (e.g., semicolon-separated lists).
- **UCUM is preferred.** UCUM is the standard biomedical units vocabulary; `unit_vocabulary=UCUM` is the recommended default. UCUM "1" is the unit "one" (dimensionless); use it for counts, scores, and ratios.

### 2.3 Provenance columns (RoP additions)

| Column | Type | Required | Shipped | Description |
|--------|------|----------|---------|-------------|
| `source_authority` | str(50) | yes | yes | Upstream authority; enumerated in §3.1 |
| `source_code` | str(255) | no | yes | Native identifier at source authority |
| `source_version` | str(50) | yes | yes | Pinned release identifier of the upstream source |
| `source_url` | text | no | yes | Deep link to authoritative definition |
| `source_retrieved_date` | date | yes | yes | Date the row was pulled from upstream |

### 2.4 Multi-collection membership

| Column | Type | Required | Shipped | Description |
|--------|------|----------|---------|-------------|
| `member_of_collections` | text[] | no | yes | Array of project tags this row serves (e.g., `["Path-ND", "GP2", "PPMI"]`) |

This is the **join column** that lets one RoP row serve many cohort projects. A new collection adopting RoP appends its tag to this array on the rows it consumes; it does not duplicate or fork rows.

### 2.5 Cross-vocabulary linkage

| Column | Type | Required | Shipped | Description |
|--------|------|----------|---------|-------------|
| `canonical_concept_id` | bigint | no | yes | OMOP concept_id used as cross-vocabulary pivot |
| `alternate_codes` | list of `{vocabulary, code}` | no | yes | Non-standard codes that map to this standard OMOP concept, from Athena "Maps to" relationships. OMOP rows only |
| `equivalent_rop_ids` | list | no | no (planned) | IDs of semantically equivalent rows from other source authorities (see §9) |

In the v2026.12 release candidate (run9), 77,952 OMOP elements carry 1,206,128 alternate codes.

Cross-references from other sources (Mondo, HPO, NINDS-CDE) are kept in `metadata_variants` (`*_xrefs`). Published relationships whose two ends are both RoP elements are shipped in `relationships.parquet` (§7.2).

### 2.6 Governance state

| Column | Type | Required | Shipped | Description |
|--------|------|----------|---------|-------------|
| `curation_status` | str(50) | yes | yes | One of: `auto-matched`, `HitL-confirmed`, `expert-curated`, `deprecated`, `under-review` |
| `curator` | str(255) | no | no | ORCID or governance-system handle of last curator |
| `curation_date` | date | no | no | Date of last curation event |
| `match_confidence` | numeric(3,2) | no | no | Confidence score `[0.0, 1.0]` from the matching system |
| `replaced_by_rop_id` | str | no | yes | For a deprecated row, the `rop_id` of the element in this release that replaces it, when the source names one |

### 2.6.1 Deprecated elements (added v2026.12)

Implemented in `rop/deprecations.py`, following GOVERNANCE.md §4.2. An element of the previous release whose `rop_id` is not in this release is kept, with:

- `is_active` = `false`
- `curation_status` = `'deprecated'`
- `replaced_by_rop_id` = the `rop_id` of the replacing element, when the source names a successor that is in this release; otherwise null
- `metadata_.deprecation` = `{reason, last_release, removed_in, replaced_by[], replacement_relationship, source_evidence}`

The reason is read from the raw layer of this release, not guessed:

| Reason | Meaning |
|--------|---------|
| `deprecated_at_source` | the source marks it deprecated (OMOP `invalid_reason` 'D') |
| `replaced_at_source` | the source marks it replaced (OMOP 'U'; OBO: now an `alt_id` of another term) |
| `obsolete_at_source` | `is_obsolete` in the OBO file (HPO, Mondo) |
| `no_longer_standard` | still valid in OMOP but no longer a standard concept |
| `absent_from_source` | not in this release's input at all |
| `vocabulary_not_in_download` | OMOP vocabulary not requested in this release's Athena download |
| `collection_renamed` | project item whose collection was renamed (its `rop_id` is `collection:item`) |
| `error_in_previous_release` | the previous row was a parsing error |
| `filtered_by_rop` | still in the source and valid; RoP dropped it |

OMOP replacements come from "Concept replaced by", then "Maps to". HPO and Mondo replacements come from `replaced_by` (the tag, or the IAO:0100001 property), in file order, or from the term the obsolete id is now an `alt_id` of. `consider` names a suggestion, not a successor: it is kept in `source_evidence` and never sets `replaced_by_rop_id`.

Deprecated rows are appended after the active rows. They have vectors in `embeddings.npy` but are not in the FAISS index, so a search never returns them.

In the v2026.12 release candidate (run9): 1,394,541 rows = 1,371,406 active + 23,135 deprecated, of which 5,439 have a replacement.

### 2.7 Search and embedding

| Column | Type | Required | Shipped | Description |
|--------|------|----------|---------|-------------|
| `search_text` | text | no | no | Text that produced the embedding. Not stored; the manifest records the recipe |
| `embedding` | vector(768) | no | no (in `embeddings.npy`) | One vector per element |

The reference embedding model is `cambridgeltl/SapBERT-from-PubMedBERT-fulltext`: mean pooling over token embeddings, 512-token truncation, L2 normalization, giving 768-dimensional float32 vectors (the encoder's hidden size; no projection). Implementations may use other models but must record the model identifier in the bundle manifest.

**Search text in v2026.12 ("two-view", V8).** Implemented in `rop.embed.two_view_texts` and `rop.embed.encode_two_view`:

1. Text 1: the name and up to 3 synonyms from `alternate_names`, joined with `; `. Code-like single tokens are skipped. Project rows get no synonyms. If there is no usable name, the description is used.
2. Text 2: the description, only when there is a name and the description differs from text 1.
3. Each text is encoded and L2-normalised. The two vectors are summed and renormalised. Elements without text 2 use text 1 alone.

The result is one 768-d vector per element. No source names or codes enter the text. v2026.08 used a different search text. `compose_search_text` in `rop/schema.py` is not used by the release.

## 3. Source Authorities and Vocabularies

### 3.1 Recognized source authorities

These are the values of `SourceAuthority` in `rop/schema.py`:

```
LOINC                  Logical Observation Identifiers Names and Codes
HPO                    Human Phenotype Ontology
OMIM                   Online Mendelian Inheritance in Man
Mondo                  Monarch Disease Ontology
OMOP                   OHDSI/Athena standardized vocabularies
NACC                   National Alzheimer's Coordinating Center
NINDS-CDE              NIH/NINDS Common Data Elements
PhenX                  PhenX Toolkit
CDISC                  Clinical Data Interchange Standards Consortium
DUO                    GA4GH Data Use Ontology (consent class vocabulary)
DICOM                  DICOM data dictionary
BIDS                   Brain Imaging Data Structure
AMP (SysBio FAIRplex)  AMP project collections
DataTecnica-derived    Curated by RoP maintainers; no upstream authority
DataTecnica-boutique   Curated project collections
```

In v2026.12:

- LOINC rows ship under `OMOP` (vocabulary `LOINC`, e.g. `OMOP:LOINC:8480-6`), not under `LOINC`.
- There are no rows with `OMIM`, `NACC` or `DataTecnica-derived`. NACC appears only as a project collection.

SNOMED CT, MedDRA, and CPT4 are intentionally **not** RoP source authorities: their licensing precludes redistribution in an open bundle. Their identifiers appear only as cross-references, in `metadata_variants` (`*_xrefs`) and in the raw layer. No SNOMED, MedDRA or CPT4 names or descriptions are redistributed in any RoP bundle.

### 3.2 Recognized vocabularies for anchor controlled fields

```
UBERON                 Anatomy ontology (cross-species)
AllenBrainAtlas        Allen Institute brain region nomenclature
NCIT                   NCI Thesaurus
FMA                    Foundational Model of Anatomy
CL                     Cell Ontology
BICCN-CCN              BRAIN Initiative Common Cell Type Nomenclature
PCL                    Provisional Cell Ontology
NCBITaxon              NCBI Taxonomy (species)
OBI                    Ontology for Biomedical Investigations (assays)
EFO                    Experimental Factor Ontology
SO                     Sequence Ontology
HGNC                   HUGO Gene Nomenclature Committee
ChEBI                  Chemical Entities of Biological Interest
```

## 4. Conditional-Required Validation

The `priority` column supports both flat values (`Required`, `Optional`) and structured conditional-required expressions:

```
Required-when-<field>-<value>
Required-when-<field>-present
Required-for-<context>
Required-or-derivable
Recommended-for-<context>
```

Examples:

```
Required                                # always required
Required-when-IsBiosample-true          # required when IsBiosample=true
Required-when-genetic-ancestry-present  # required when any AncestryGenetic* field populated
Required-for-tissue-biosamples          # required when SampleTypeControlled is a tissue
Required-or-derivable                   # required unless transformable from other fields
```

Implementations must parse these expressions and enforce them at validation time. The reference parser is in `rop/validate.py`. `priority` is used by the anchor definitions; it is not a column of the released `elements.parquet`.

## 5. The Core Anchor Themes

The Core Anchor CDEs constitute the strictly-typed floor of the contract. Any cohort claiming interoperability must declare all anchors in the themes relevant to the data being submitted. Anchor definitions live in `data/anchors/` as JSON files; their full content is normative. `docs/ANCHORS.md` is the human-readable reference.

There are 13 themes in 15 files, with 224 anchors. Earlier documents called them "tiers" or "modules".

| Theme | Name | File(s) |
|-------|------|---------|
| 1 | Identity | `01_identity.json` |
| 2 | Time | `02_time.json` |
| 3 | Sex | `03_sex.json` |
| 4 | Ancestry & Pedigree | `04_ancestry_pedigree.json` |
| 5 | Biosample (5a core, 5b anatomy/cell type) | `05_biosample.json`, `05b_anatomy_celltype.json` |
| 6 | Omics Platform | `06_omics.json` |
| 7 | Imaging Acquisition Metadata (DICOM/BIDS) | `07_imaging_acquisition.json` |
| 8 | Clinical Assessment Instruments | `08_clinical_instruments.json` |
| 9 | Governance & Consent | `09_governance.json` |
| 10 | Data Asset References | `10_data_assets.json` |
| 11 | Summary Statistics | `11_summary_stats.json` |
| 12 | Clinical Concepts | `12_clinical_concepts.json` |
| 13a | Discoverability: Resources | `13a_resources.json` |
| 13b | Discoverability: Special Collections | `13b_collections.json` |

### 5.1 Theme 1: Identity

The prerequisite that everything else attaches to. `IndividualID` is the cohort-unique participant identifier and the FK target for biosample, visit, and observation rows. `IndividualAliases` records cross-cohort/cross-system alias mappings as structured `{authority, identifier, linkage_method, linkage_confidence}` entries, supporting federated identification across sparse datasets without forcing every consumer to load the alias map. See `data/anchors/01_identity.json`.

### 5.2 Theme 2: Time

Strict canonical representations: ISO date, sequential visit number, fractional years from enrollment. A baseline anchor (`VisitBaselineDate`) is required so that the three representations are mutually convertible. See `data/anchors/02_time.json`.

### 5.3 Theme 3: Sex

Three distinct concepts kept separate: chromosomal sex (genetic), sex assigned at birth (clinical/administrative), gender identity (self-reported). Conflation is a validation error. See `data/anchors/03_sex.json`.

### 5.4 Theme 4: Ancestry & Pedigree

Self-reported race and ethnicity (OMB), self-reported ancestry (free), genetic ancestry at superpopulation and subpopulation granularity, with required companion fields for method and reference panel; plus pedigree fields. See `data/anchors/04_ancestry_pedigree.json`.

### 5.5 Theme 5: Biosample

Identity, lineage (parent/child for aliquots), external ID cross-references, free-text tissue description with parallel controlled vocabulary, anatomical region with vocabulary and code, hemisphere, cell type with vocabulary and code, species of origin. See `data/anchors/05_biosample.json` and `data/anchors/05b_anatomy_celltype.json`.

### 5.6 Theme 6: Omics Platform

Six-axis LOINC clinical assay structure (Component, Property, Time, System, Scale, Method) with documented Property-axis extensions for omics-specific quantities and a Method-axis platform sub-block (vendor, model, kit, batch, reference assembly, pipeline software, pipeline source repository, commit, container image, config reference). See `data/anchors/06_omics.json`.

### 5.7 Theme 7: Imaging Acquisition Metadata

DICOM/BIDS-aligned acquisition metadata: what was acquired, on what hardware, with what parameters, and to what quality. Post-acquisition results belong to Theme 11; binary file references belong to Theme 10. Present since v2026.04. See `data/anchors/07_imaging_acquisition.json`.

### 5.8 Theme 8: Clinical Assessment Instruments

Instrument-level metadata for clinical assessment instruments (cognitive, motor, neuropsychiatric, mood, functional, quality of life). Item-level CDEs are ordinary RoP rows that reference their parent instrument. See `data/anchors/08_clinical_instruments.json`.

### 5.9 Theme 9: Governance & Consent

DUO-aligned consent class with restriction modifiers, jurisdictional regulation, sharing/compute/recontact controls (re-share, download, cloud compute, participant re-contact, PI re-contact, re-consent), statistical disclosure control thresholds, and accountability contacts (IRB protocol, DAC, DUA reference, registration of record, PI contact, data steward contact). Required for any data flowing through Forge for re-distribution. See `data/anchors/09_governance.json`.

### 5.10 Theme 10: Data Asset References

GA4GH DRS-aligned pointers to external binary data assets (VCF, BAM, CRAM, FASTQ, counts matrices, h5ad, DICOM, NIfTI, mzML, etc.) associated with biosamples or individuals. Includes asset URI, type, format, sample scope, access protocol, companion index URI, integrity checksum, GA4GH Passport authorization requirements, reference assembly for genomic assets, and per-asset licensing. Required for any cohort whose RoP submission references retrievable binary data. See `data/anchors/10_data_assets.json`.

### 5.11 Theme 11: Summary Statistics

Describes result datasets (GWAS summary statistics, effect-size tables, QTL maps, polygenic scores, PCA/UMAP loadings) as datasets, with provenance, scope, method and software. Per-result rows are referenced through Theme 10. See `data/anchors/11_summary_stats.json`.

### 5.12 Theme 12: Clinical Concepts

General clinical terminology (diagnoses, drugs, procedures, labs, vital signs, observations, devices, specimens, adverse events), with OMOP CDM concept structure as the backbone: each concept has an OMOP `concept_id`, with the source vocabulary code and version kept alongside. See `data/anchors/12_clinical_concepts.json`.

### 5.13 Theme 13: Discoverability

13a catalogs resources (entities with a stable identity, an owner and a URL that exist independently of any one dataset) and the relationships among them. 13b is the registry of project-specific curated CDE collections. See `data/anchors/13a_resources.json` and `data/anchors/13b_collections.json`.

## 6. Content Hashing and Change Detection

The element model defines a `content_hash` (SHA-256 hex), computed by `compute_content_hash` in `rop/schema.py`. It is not shipped in v2026.12; shipping it is planned. The hash input is a canonical JSON serialization (sorted keys, no whitespace) of the following fields:

```python
{
  "description":              row.description,
  "item_type":                row.item_type,
  "values":                   row.values,
  "value_set_ref":            row.value_set_ref,
  "source_authority":         row.source_authority,
  "source_code":              row.source_code,
  "source_version":           row.source_version,
  "alternate_names":          sorted(row.alternate_names.split("|")),
  "collections":              sorted(row.member_of_collections or []),
  "metadata_":                canonicalize_jsonb(row.metadata_),
  "unit_of_measure":          row.unit_of_measure,
  "unit_vocabulary":          row.unit_vocabulary,
  "plausible_min":            row.plausible_min,
  "plausible_max":            row.plausible_max,
  "numeric_precision":        row.numeric_precision,
  "cardinality":              row.cardinality,
  "missing_value_convention": row.missing_value_convention
}
```

Excluded from the hash: `id`, `rop_accession`, audit timestamps, governance state (`curation_status`, `curator`, `curation_date`, `match_confidence`), derived fields (`embedding`, `search_text`), and lifecycle fields (`is_active`, `replaced_by_rop_id`).

Planned uses of the hash:
- Embedding rebuild triggers (only re-embed when content actually changes). v2026.12 re-embeds every row.
- Bundle fingerprinting (consumers detect changed rows since the prior bundle)
- Idempotent re-ingest from upstream sources

## 7. Bundle Format

A RoP release bundle (from v2026.12) is a directory of five files, written by `scripts/package_release.py`:

```
elements.parquet        # element rows (§2.0); active rows first, deprecated rows after
embeddings.npy          # N × 768 float32, row-aligned with elements.parquet (every row, deprecated included)
embeddings.faiss        # FAISS IVF4096,Flat, inner product; active rows only
relationships.parquet   # relationships between RoP elements (§7.2); from v2026.12
manifest.json           # bundle metadata (§7.1)
```

Rules:

- Row *i* of `embeddings.npy` is the vector of row *i* of `elements.parquet`, read in file order.
- The FAISS index holds only active rows. Its ids are row numbers of `elements.parquet` (file order), so a search result indexes `elements.parquet` directly. Vectors are unit length, so inner product equals cosine similarity.
- There is no README or LICENSE file inside the bundle. License terms are in the manifest and in the distribution repository.

`rop/bundle.py` (the older `rop.parquet` layout) is legacy and is used only by `rop/cli.py`.

### 7.1 Manifest schema

Statistics are computed from the files. Top-level keys:

```
version                 "v2026.12"
created                 ISO-8601 UTC timestamp
description, status, authors, organization, license
total_size_bytes, total_size_human
statistics:
  total_cdes, active_cdes, deprecated_cdes, deprecated_by_source_authority,
  foundation_cdes, boutique_cdes, amp_cdes, by_source_authority,
  boutique_collections, amp_collections, collections,
                          (these seven count active elements only; counts_note says so)
  embedding_model, embedding_dim,
  faiss_index_type, faiss_indexed_rows, faiss_metric
sources                 list of source names
files:
  <name>: {size_bytes, size_human, sha256}
build:
  code_commit, code_dirty, run_id, search_text, encoding, inputs,
  and other build notes (e.g. carried-over sources, relationships)
```

`build.search_text` records the search-text recipe (§2.7). `build.inputs` records the input files and their checksums.

### 7.2 relationships.parquet

Built by `rop/normalize/relationships.py`. One row per relationship published by a source whose two ends are both RoP elements (deprecated elements included). Columns:

```
subject_rop_id, relationship, qualifier, object_rop_id, annotations,
source, raw_snapshot, raw_table, raw_row
```

The relationship name, direction and annotations are kept verbatim from the source (Athena `relationship_id`, OBO tag, OWL property IRI, CDISC column). Where a source publishes both directions, both rows are kept. The only normalization is resolving each end to a `rop_id`. An Athena concept_id resolves to one element: the active one when a deprecated row shares its concept_id (the concept's code changed); when every row with that concept_id is deprecated, the most recently deprecated one (latest `removed_in`). Two active elements with one concept_id stop the build. Relationships with an end outside RoP are not written; they stay in the raw layer. Run9 has 4,889,211 rows.

## 8. Versioning and Deprecation Policy

### 8.1 Release cadence

Version strings have the form `vYYYY.MM` (v2026.04, v2026.08, v2026.12). Releases come about every four months. GOVERNANCE.md §4.1 allows off-cycle corrections; no patch-version format is defined yet.

Distribution: Hugging Face dataset `DataTecnica/RoP_biomedical`. From v2026.12, the release files sit at the repository root and each release is a git tag. v2026.04 and v2026.08 were published as folders and are now also tagged. v2026.12 is a private draft and is not yet published. See `docs/DISTRIBUTION.md`.

### 8.2 ID stability

Implemented (on `rop_id`): an element of the previous release that is missing from this release is kept as a deprecated row, with `is_active=false` and, when the source names a successor in this release, `replaced_by_rop_id` (§2.6.1). A `rop_id` from the previous release therefore still resolves to a row. Rows already deprecated in the previous release are copied unchanged, so a deprecation keeps its original reason, `last_release` and `removed_in`. Previous rows are matched by their stored `rop_id`; for v2026.08, whose `rop_id` column held a UUID on project rows only, it is computed from the source accession. Those v2026.08 UUIDs do not resolve in v2026.12.

Planned (on `rop_accession`): minted `RoP:NNNNNNN` accessions that are never recycled. This needs a registry.

### 8.3 Backward compatibility commitment

For any major version of RoP:
- Every `rop_id` present in release N resolves to a row in release N+1, active or deprecated
- Deprecated elements are marked, not removed
- Schema column additions are backward-compatible; column removals require a major version bump

The same guarantee for `rop_accession` is planned (§8.2).

### 8.4 Source authority version pinning

Each row's `source_version` is the exact upstream release the row was derived from. Rows are rebuilt from the pinned upstream inputs at each release; the manifest records the inputs and their checksums.

Planned, once `content_hash` is shipped (§6):
- If content unchanged → `source_version` updated, `content_hash` unchanged
- If content changed → `source_version` updated, `content_hash` recomputed, embedding rebuilt

## 9. Equivalence Claims

Planned. `equivalent_rop_ids` is defined in the element model but not populated or shipped. Until then, cross-source links are available as published relationships in `relationships.parquet` (§7.2) and as cross-references in `metadata_variants`.

The intended rules: the `equivalent_rop_ids` array expresses semantic equivalence between RoP rows from different source authorities. A claim of equivalence is asserted by:

1. Cross-source xref co-reference (Mondo/HPO/NINDS External_Id_* fields agree on a target identifier; or OMOP CONCEPT_RELATIONSHIP 'Maps to' edges link concepts), *plus*
2. Either identical OMOP `canonical_concept_id` *or* expert curation (`curation_status` ∈ `{HitL-confirmed, expert-curated}`)

Equivalence is **symmetric** but not stored bidirectionally; consumers querying equivalence must check both directions.

Equivalence is **not transitive** by default — chains of `A ≡ B ≡ C` may require curator review before asserting `A ≡ C`. This prevents cascading false equivalences from low-confidence machine matches.

## 10. Conformance

A data submission is **RoP-conformant** at level N when all listed requirements are met. Levels 1–9 stack analytically. The attestations S, D, P, A, R and C are orthogonal: a cohort can be analytically conformant at any level without them, but each one gates a specific class of downstream use. The same table is in `docs/ANCHORS.md`.

| Level / Attestation | Requirement |
|---------------------|-------------|
| 1 | Required columns from §2 are present and validated, AND Theme 1 (Identity) declared |
| 2 | + Theme 2 (Time) anchors declared and convertible |
| 3 | + Theme 3 (Sex) anchors declared without conflation |
| 4 | + Theme 4 (Ancestry & Pedigree, ancestry subset) declared with required companion fields |
| 5 | + Theme 5 (Biosample) declared with valid lineage |
| 6 | + Theme 6 (Omics Platform) declared with six-axis structure |
| 7 | + Theme 7 (Imaging Acquisition) |
| 8 | + Theme 8 (Clinical Instruments) |
| 9 | + Theme 12 (Clinical Concepts) |
| **S** | + Theme 9 (Governance) declared with consent class, regulation, sharing controls, contacts |
| **D** | + Theme 10 (Data Assets) declared with GA4GH-aligned URI, type, format, scope, access protocol |
| **P** | + Theme 4 (pedigree subset) |
| **A** | + Theme 11 (Summary Statistics) |
| **R** | + Theme 13a (Resources) |
| **C** | + Theme 13b (Collections) |

Conformance levels stack: a Level-3 submission satisfies Levels 1, 2, and 3. Cross-cohort meta-analysis eligibility starts at Level 3 (clinical), Level 6 (multi-omics), Level 7 (imaging), Level 8 (cognitive/motor) or Level 9 (EHR-style), and in all cases requires Sharing-Ready (S) status. Computational re-analysis on raw or processed binary data requires Asset-Linked (D) status. A submission missing S can support intra-cohort analysis but is not eligible for re-distribution; a submission missing D can support metadata-driven analysis but not pipeline re-execution.

## 11. Beyond Biomedicine

The structural pattern of this specification — strictly-typed anchors, source-authority provenance, content-hash change detection, conditional-required validation, equivalence graphs, embedding-driven matching — is domain-agnostic. Implementers in other verticals (financial, environmental, legal, manufacturing, education) can fork this scaffolding, replace §3 (source authorities), §5 (anchor themes), and the JSON anchor definitions in `data/anchors/`, and run the same governance pattern.

We aim to keep a clear separation between the domain-agnostic core (validation engine, embedding pipeline, bundle format, conditional-required parser) and the biomedical-specific instantiation (anchor themes, default vocabularies, source authorities). Pull requests that strengthen this separation are welcome.

## 12. References

- HL7 LOINC, https://loinc.org/
- Human Phenotype Ontology, https://hpo.jax.org/
- OMIM, https://omim.org/
- Mondo Disease Ontology, https://mondo.monarchinitiative.org/
- OHDSI Athena, https://athena.ohdsi.org/
- DICOM, https://www.dicomstandard.org/
- BIDS, https://bids.neuroimaging.io/
- GA4GH Data Use Ontology, https://github.com/EBISPOT/DUO
- UBERON, http://uberon.org/
- Cell Ontology, http://obofoundry.org/ontology/cl.html
- BRAIN Initiative Cell Census Network, https://www.biccn.org/
- Allen Brain Atlas, http://atlas.brain-map.org/
- SapBERT, https://huggingface.co/cambridgeltl/SapBERT-from-PubMedBERT-fulltext
