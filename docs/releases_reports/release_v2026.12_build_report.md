# RoP v2026.12 draft build: logging review and first logged run

Status: **private draft, not published.** Sections 1–6 describe the first
logged build (run2); section 7 the rebuild after the review fixes (run4);
section 8 the build from the raw layer (run6); section 9 the embedding
evaluation of run6; section 10 the code-review fixes (run7) and the V8
embedding (run7); section 11 deprecated elements and the alternate-codes fix
(run9, the current release candidate). Built 2026-12-16/18 on branch
`release/v2026.12-pipeline`. Logs: `logs/v2026.12/run2/` (local stages) and
`/work/v2026.12/logs/run2/gpu/` on HSRN (GPU stages; pod clock is UTC, one
hour behind CET).

## 1. The pipeline (Figure 1 of the Data Descriptor)

| Stage | What runs | Where |
|---|---|---|
| inputs | checksums of every input file, git commits of cloned sources | `scripts/build_release.py` |
| download | HPO, Mondo, DUO, BIDS (git), CDISC, PhenX (HTTP) | `rop/ingest/{hpo,mondo,duo,bids,cdisc,phenx}.py`, `rop/ingest/_common.py` |
| raw | each source as published, one snapshot per input checksum (since run5) | `rop/raw.py` |
| normalize | one module per open source, from the raw snapshot to the common schema (was `ingest` until run4) | `rop/normalize/<source>.py` |
| loinc6 | LOINC six-axis fields from Athena relationships | `scripts/enrich_athena_loinc_six_axis.py` |
| edges | cross-vocabulary edges from parser xrefs | `rop/equivalence.py` |
| dedup | one element per authority and code; links; canonical concept | `scripts/sprint1_dedup_pass1.py` |
| boutique | project collections (combined file split by Source, GP2) | `scripts/ingest_boutique_cdes.py` |
| carryover | AMP, and DUO, copied from v2026.08 | `scripts/build_release.py` |
| merge | foundation + collections + carried-over rows | `scripts/merge_boutique_with_foundation.py`, `scripts/merge_amp_with_foundation.py` |
| relationships | relationships as each source states them, both ends RoP elements | `rop/normalize/relationships.py` |
| validate | element rules over every row | `rop/validate.py` |
| profile | data-quality checks, comparison with v2026.08 | `scripts/build_release.py` |
| embed + index | search_text (V8 two-view since run7; V1 clean before), SapBERT, IVF4096 (GPU) | `scripts/embed_two_view.py` (V8) or `scripts/figure3_embedding_summary.py reembed` (V1), `rop/embed.py` |
| package | files, SHA-256, manifest | `scripts/package_release.py` |

Run with `scripts/build_release.py --version 2026.12` (local) and
`scripts/build_release_gpu.py` (GPU pod `deploy/k8s/release_gpu.yaml`).
The old per-release scripts (`sprint1_download_all.py`, `package_*_bundle.py`,
`embed_*_incremental.py`, `build_v2026_08_faiss.py`) are not used.

## 2. Logging gaps found and filled

- Parsers dropped rows silently in about 20 places; each now calls
  `note_skip(source, reason)` and the counts are in the log and summary.
- Rows skipped on a schema error were logged one by one but never counted.
- No record of synonyms split at commas or of NINDS answer lists repeated:
  both are now counted (`note_event`).
- Merge and packaging scripts printed to the console with hard-coded
  v2026.04/v2026.08 paths; they now take paths as options and their output
  is captured in the run log.
- No input checksums or source commits: `runs/<v>/<run>/inputs.json`.
- Element validation (`rop/validate.py`) was never run on the release table.
- One log per run with millisecond timestamps and `file:line` on every line
  (`rop/runlog.py`), plus `findings.jsonl` and `summary.json`.

## 3. Bugs the logged run exposed (fixed)

| Problem | Effect | Fix |
|---|---|---|
| `sprint1_download_all.py` calls every parser with `sources_dir`; the DICOM parser takes none | DICOM could not be ingested by the orchestrator | parsers called explicitly |
| `git_clone` timeout 300 s; a timed-out clone left a `.git`-only folder that the next run treated as cached | a broken Mondo could be used silently | timeout `ROP_GIT_CLONE_TIMEOUT` (1800 s), partial clones removed, empty clones refused, git stderr logged |
| macOS framework Python has no root certificates | CDISC and PhenX downloads failed | certifi bundle when `SSL_CERT_FILE` is unset (verification stays on) |
| DUO repository ships only OWL since 2022; the parser reads OBO | DUO cannot be re-ingested | DUO carried over from v2026.08 (unchanged since 2022) |
| DuckDB 2.0 removed `fetch_record_batch()` | LOINC six-axis and dedup would fail | `to_arrow_reader()` with fallback |

## 4. Data findings (not fixed: need a decision)

Ordered by impact. "Also in v2026.08" means the published release has it.

1. **Dedup drops distinct OMOP concepts that share a code string across
   vocabularies.** 14,375 code strings are shared by 29,422 concepts; one
   survives per code, so **15,047 concepts are lost** (genes, drugs, DRGs,
   NAACCR items). Which one survives is arbitrary: code `100` kept the gene
   ASIC1 in v2026.08 and a NAACCR item now. Also in v2026.08. *Fix: dedup key
   (authority, vocabulary, code) for OMOP.*
2. **Synonyms split at commas and semicolons**: 8,244 values in HPO, Mondo and
   OMOP (e.g. "lymphedema, hereditary, II" became three synonyms; dm+d drug
   names split mid-name). Also in v2026.08. *Fix: OBO and Athena synonyms are
   already one string each; do not re-split them.*
3. **NINDS answer lists written twice**: 10,557 export rows (5,279 elements
   after dedup) read "Yes;No | Yes;No" because codes and labels are joined
   even when identical. Also in v2026.08. *Fix: pair each code with its label
   ("1=Yes"), or write the list once when they match.*
4. **All 3,445 project and AMP rows break the element schema**: `item` is
   empty (the boutique ingest never sets it), `curation_status` "reviewed" is
   not an allowed value, cardinality invalid; AMP has invalid status and
   empty `alternate_codes`. Also in v2026.08. *Fix: build rows through
   `RoPElement` in both ingest scripts.*
5. **`rop_id` is empty for every open-source element** (1,352,273 rows);
   only project rows have one. Also in v2026.08. *Decide: populate, or drop
   the column and document row position as the identifier.*
6. **1,915 PhenX descriptions contain U+FFFD** ("R�s FIRST NAME"): PhenX
   CSVs are Windows-1252 but read as UTF-8 with replacement. *Fix: detect
   encoding, fall back to cp1252.*
7. **758 PhenX rows skipped for no variable name**; 29 LOINC answers stored as
   items ("0 = None"); 2,397 OMOP descriptions under 3 characters (NAACCR,
   OSM, LOINC). To review.
8. **Every project row except GP2 appears twice** (CARD-PathND and its
   programme), as in v2026.08: 1,251 duplicate (authority, code) pairs.
   Kept, as decided; to revisit.
9. Element rules: 668 PhenX and 279 NINDS numeric elements have bounds but
   no unit.

Improvements since v2026.08: NINDS no longer has the 24 corrupted elements or
the ~200 junk collection names (bibliographic references, timestamps) that
the May export produced (86 NINDS collections now, 290 before).

## 5. What changed from v2026.08

| Source | v2026.08 | v2026.12 draft |
|---|---|---|
| OMOP (Athena v20260829) | 1,196,895 | 1,218,390 |
| PhenX | 36,064 | 36,273 |
| Mondo | 27,983 | 31,830 |
| CDISC | 27,924 | 28,187 |
| HPO | 19,389 | 19,999 |
| NINDS-CDE (export 2026-12-16) | 12,114 | 11,897 |
| DICOM | 4,668 | 4,668 |
| BIDS | 991 | 994 |
| Project collections | 2,910 | 2,910 |
| AMP (carried over) | 535 | 535 |
| DUO (carried over) | 35 | 35 |
| **Total** | **1,329,508** | **1,355,718** |

OMOP vocabularies: NAACCR 22,688 → 39,739 (non-standard concepts kept, as
decided); Nebraska Lexicon 4,187 → 0 (all deprecated in Athena); CVX, ABMS
and six small vocabularies → 0 (not in the Athena request). Collections are
identical to v2026.08 in membership counts, except that PARTS is now named
PART (section 11).

Search text: clean recipe (name; up to 3 synonyms, none for project rows;
description; no source names or codes). SapBERT, mean pooling, 512 tokens,
L2-normalised; IVF4096,Flat inner product.

## 6. GPU stages and the draft bundle

- Encoding: 1,355,718 elements in 796 s on an A100 (about 1,750 per second);
  IVF4096 index in 132 s (cells trained on the GPU).
- Packaging checks passed: embeddings and elements have the same row count,
  the vectors are unit-length (sampled), and the index holds every element.
- Spot retrieval check (nprobe 32): "Parkinson disease", "systolic blood
  pressure", "MoCA total score" and "APOE genotype" return the expected
  elements at rank 1.
- Bundle: `/work/v2026.12/rop_v2026.12/` on HSRN (rop-pvc), 7.9 GB:

  | File | SHA-256 |
  |---|---|
  | elements.parquet | 9778c2b8258d30dcfcaf616afc8c4490ef8b101d652b8409c32849338dce0e2b |
  | embeddings.npy | bd6011d5d0f17e64… (full value in manifest.json) |
  | embeddings.faiss | 268755d41e92dbad… (full value in manifest.json) |

  Manifest copy: `logs/v2026.12/run2/gpu/manifest.json`. Elements built at commit
  6ebd51e (clean tree); GPU stages at the branch head. Status "DRAFT, private: not for redistribution".

Bugs found in the GPU stages (fixed): the runner treated the embedding
script's normal `sys.exit(0)` as a failure; the packaging script's table
placeholder `EL` also matched inside "SELECT"; the bundle's elements file was
a symlink and is now a real file.

## 7. Rebuild (run4) after the review fixes

Logs: `logs/v2026.12/run4/` (run3 had the same fixes except LOINC synonyms,
which Athena stores as one ';'-delimited string and run3 kept unsplit).

| Fix | Effect in run3 |
|---|---|
| OMOP dedup key includes the vocabulary | OMOP 1,218,390 → 1,233,437 (15,047 concepts restored) |
| Synonyms no longer split at commas (CDISC and LOINC, including LOINC in Athena, split on ';') | "lymphedema, hereditary, II" stays one synonym |
| PhenX: all answers kept, per-line encoding, byte-order mark | 36,273 → 36,912 elements (639 recovered); 23,493 full answer lists; U+FFFD 1,915 → 0 |
| DUO read from OWL | 37 current terms (2 deprecated skipped); no carry-over |
| Project rows built through RoPElement; AMP rows normalised | schema parse errors 3,445 → 0 |
| rop_id from the source accession (`rop/identifiers.py`) | 1,371,406 rows, all distinct, none missing |

Total: 1,371,406 elements. Open: the value-domain schema (NINDS lists, LOINC
answers, NAACCR values as permitted values of their questions), project items
present in two collections (1,251), and short-code descriptions of answer
and value concepts (2,403).

## 8. Raw and normalization layers; release candidate (run6)

Every source is first kept as published (`rop/raw.py`: Athena tables, OBO
lines, OWL triples, CSV rows with every column, the BIDS schema, the DICOM
dictionary), then normalized on top (`rop/normalize/<source>.py`); the
originals are kept. Each normalizer was checked against the file parser it
replaces (`scripts/check_normalize_parity.py`): identical for NINDS, PhenX,
CDISC, HPO, Mondo, DUO, DICOM, BIDS and the project collections. Athena: 19 of
1,233,437 concept names differ because the raw layer keeps a leading quoted
word (`"y set" tubing…`) that the CSV reader stripped; Athena files are
tab-separated without quoting, so the raw value is the published one.

`relationships.parquet` holds 4,811,858 relationships with their source's own
name and direction (Athena `relationship_id`, OBO tags with qualifiers and
annotations, DUO `rdfs:subClassOf`, CDISC codelist membership); both ends are
RoP elements, 0 dangling. Relationships to identifiers outside RoP are counted,
not kept.

| Fix | Effect |
|---|---|
| Dedup ties broke at random (32 threads) | two runs over the same inputs kept different rows (run4 vs run5: 8,485 CDISC items, 526 NINDS metadata lists); ties now break on input order, output byte-identical across runs |
| CDISC term in several codelists | the readable submission value is the item, the others alternate names: short-code items 19,087 → 2,746 |
| HPO no longer ships UMLS cross-references in `hp.obo` (0 of 20,606 terms in the 2026-12-09 release) | Monarch's HP–UMLS mapping set (`umls_hp.sssom.tsv`, 19,214 rows, SSSOM licence "unspecified") added as a raw-layer source; not in the bundle, no RoP relationships (UMLS is not a RoP vocabulary) |

Run6 (commit 2b071ec, all stages ok, 0 error findings): 1,371,406 elements,
rop_id all distinct. Bundle `rop_v2026.12_run6` (8.0 GB): elements.parquet
`019e4982…`, embeddings.npy `0cab73ce…`, embeddings.faiss `a041d744…` (IVF4096,
inner product, all 1,371,406 vectors), relationships.parquet `2280332b…`.

## 9. Embedding evaluation of run6

Same model (SapBERT) and procedures as the v2026.08 comparison
(`scripts/search_text_ablation.py`, `scripts/figure_topics.py`), on run6.
Recall@10 on held-out cross-source equivalents (pairs from codes, never text;
UMLS pairs rebuilt from the HP–UMLS mapping set):

| Search text | v2026.08 | run6 |
|---|---|---|
| V0, as released in v2026.08 | 0.342 | 0.335 |
| V1, clean (used in run6) | 0.810 | 0.801 |
| V8, name+synonyms and description encoded separately | 0.870 | 0.856 |

UMLS pairs (1,036 test pairs on run6): V1 0.872 → 0.882, V8 0.929 → 0.932.
Topic clusters (UMAP + HDBSCAN, V1): 183 → 198 clusters, AMI with source
0.399 → 0.400, AMI with keyword topics 0.514 → 0.518. The data fixes leave
the embedding space as it was: 85% of sampled elements have byte-identical
search text. The gain is the search text recipe (V0 → V1 → V8).

Open: V8 for the release (better on every pair set, twice the encoding;
built in section 10); redistribution of the Athena vocabularies and of UMLS
identifiers in Mondo cross-references; the decisions listed in section 7.

## 10. Code-review fixes (run7) and the V8 embedding

A review of PR #4 found eight problems, none of which touched run6's inputs
(commit fb11639):

| Problem | Fix |
|---|---|
| A cached-clone check ran `git rev-parse` in folders without their own `.git`, recording rop_build's commit | the folder must have its own `.git` |
| One invalid project row stopped the boutique stage; CSVs decoded strictly | invalid rows skipped and counted (`validation_error`); every CSV decoded line by line (UTF-8, cp1252, Latin-1) with a warning |
| Raw CSV reader kept Python's 131,072-character cell limit | no limit |
| PhenX CSVs placed directly in `phenx/` were not snapshotted | same file list as the parser |
| A missing DUO stopped the raw stage before the carry-over | raw stage skips it; normalize carries it over |
| OBO values with two tokens read as relation + target (`xref: MEDDRA:10022016 "Inguinal hernia"`) | only `relationship` and `intersection_of` carry a relation; quoted labels dropped |
| PhenX file parser and raw normalizer took different answer cells | same cells |
| Athena six-axis map compared `vocabulary_id` untrimmed | trimmed |

`READER_VERSION` 2. Run7 (full local build, all stages ok, 0 error findings)
matches run6: elements identical apart from the build date
(`source_retrieved_date`, and the date in git sources' `source_version`);
relationships identical apart from the raw snapshot id (the quoted-label
xrefs point to vocabularies outside RoP, so no row changes).

**V8 embedding** (commit ab8eaba): each element is encoded as "name; up to 3
synonyms" (none for project rows) and, when it says something else, as its
description; the two L2-normalised vectors are averaged and renormalised
(`rop.embed.two_view_texts`, `encode_two_view`; `scripts/embed_two_view.py`;
`build_release_gpu.py --search-text two_view`). One vector per element, as
before; 464,883 elements get a description vector. The vectors equal the
ablation's V8 (cosine ≥ 0.9999999 on a sample). On the A100: encoding 786 s,
IVF4096 index 144 s (cells trained on the GPU).

Exact search over all 1,371,406 elements, held-out test pairs (2,326 queries):

| Pairs | V1 (run6 bundle) | V8 (run7 bundle) |
|---|---|---|
| all, recall@1 | 0.414 | 0.518 |
| all, recall@10 | 0.786 | 0.846 |
| UMLS (HPO–Mondo) | 0.868 | 0.923 |
| Mondo–HPO | 0.750 | 0.833 |
| NCIt–CDISC | 0.521 | 0.604 |
| AMP–OMOP | 0.146 | 0.232 |

Free-text queries (IVF, nprobe 32): "Parkinson disease", "systolic blood
pressure", "MoCA total score", "APOE genotype", "current smoker" and "age at
onset of motor symptoms" give the same top 3 with both, except that V8 ranks
the OMOP APOE gene-variant measurement third for "APOE genotype" (V1: a NACC
field). Packaging checks passed (unit-length vectors; index holds every
element).

Bundle `rop_v2026.12_run7_v8` on HSRN (8.4 GB): elements.parquet `be8593a7…`,
embeddings.npy `9ec87acd…`, embeddings.faiss `7f2c3fe9…`,
relationships.parquet `5498b9b7…`; the manifest records the search text.
Logs: `logs/v2026.12/run7/` (local stages) and `logs/v2026.12/run7/gpu/`.
The run2 and run4 bundles and run folders were removed from the PVC (logs
kept); run6 (V1) and run7 (V8) remain.

Open: confirm V8 (run7) for the release; where to publish the draft for
review (earlier releases are public on Hugging Face, `DataTecnica/RoP_biomedical`).

## 11. Deprecated elements and alternate codes (run9)

Two problems found after run7, both fixed in run9 (2026-12-18).

**Alternate codes were empty.** v2026.08 had 46,811 alternate codes on 10,072
elements; run2–run7 had none. Athena leaves `standard_concept` blank for
non-standard concepts, DuckDB reads the blank as NULL, and the Maps-to filter
`c1.standard_concept != 'S'` is never true for NULL, so the dedup step found
0 Maps-to edges. The filter is now `IS DISTINCT FROM 'S'`
(`scripts/sprint1_dedup_pass1.py`). Run9: 1,206,128 alternate codes on 77,952
OMOP elements (NDC 1,006,237; RxNorm 54,580; Nebraska Lexicon 34,208; VANDF
24,619; NAACCR 23,671; dm+d 13,102; ...).

**Elements of v2026.08 disappeared without a trace.** 23,135 elements of
v2026.08 (compared by `rop_id`) are not in this release. GOVERNANCE.md §4.2
says published references must keep resolving, so they are now carried as
deprecated rows (`rop/deprecations.py`, new stage `deprecated` after `merge`):

- `is_active` false (new column; true for every other row);
- `curation_status` 'deprecated';
- `replaced_by_rop_id` (new column): the element that replaces it, when the
  source names one that is in this release;
- `metadata_.deprecation`: reason, last release (v2026.08), release that
  removed it (v2026.12), all replacements and the relationship that gave
  them, and the source evidence (Athena status and dates; OBO obsolescence
  reason and tracker link; whether the code is still in the input).

Why each left, read from this release's raw layer:

| Reason | Elements | With replacement | Notes |
|---|---:|---:|---|
| deprecated at source | 20,866 | 4,561 | Athena 'D': NAACCR values (NAACCR v26, June 2026), Nebraska Lexicon (July 2026), some LOINC, VANDF, DRG |
| replaced at source | 685 | 685 | Athena 'U', with "Concept replaced by" |
| absent from source | 637 | 0 | 623 NINDS CDEs no longer in the export; 12 CDISC terms; 1 OMOP; 1 PhenX |
| obsolete at source | 435 | 129 | Mondo 383 (306 out of scope, 77 merged), HPO 52 (all merged) |
| no longer standard | 214 | 0 | still valid in Athena, now non-standard (mostly LOINC) |
| vocabulary not in download | 210 | 0 | CVX, ABMS and six small vocabularies not requested from Athena |
| collection renamed | 60 | 60 | project collection PARTS renamed PART (`rop/normalize/boutique.py`) |
| error in previous release | 28 | 4 | 24 NINDS rows made from citation text, 3 garbled PhenX names, 1 malformed DUO id |
| **Total** | **23,135** | **5,439** | |

About 700 of the Athena ones were already deprecated before v2026.08 was
built: v2026.08 shipped concepts that were invalid in its own Athena
download. The `profile` stage now compares active rows only and reports the
deprecated rows apart.

Deprecated rows are embedded (`embeddings.npy` stays row-aligned with
`elements.parquet`) but left out of the FAISS index: its ids are the row
numbers of the active rows, so a search never returns a deprecated element.
They are appended after the active rows, which keep run7's order.

**Run9.** Full local build, all stages ok, 0 error findings; a second full
build (run8 with a re-run from `merge`) gave the same tables. Compared with
run7, the active rows are identical apart from `alternate_codes` and the
build date. Relationships: 4,889,211 (run7 4,811,858); the 77,353 more are
Athena relationships of deprecated concepts (value/schema links and Maps to
toward current concepts), kept because both ends are now RoP elements.

| | run7 | run9 |
|---|---:|---:|
| Elements | 1,371,406 | 1,394,541 |
| Active | 1,371,406 | 1,371,406 |
| Deprecated | 0 | 23,135 |
| Elements with alternate codes | 0 | 77,952 |
| Relationships | 4,811,858 | 4,889,211 |
| Indexed vectors | 1,371,406 | 1,371,406 |

GPU (A100): encoding 854 s, embed stage 1,004 s, package 10 s. The active
rows' vectors equal run7's V8 vectors (min cosine 0.99999976 on 20,000 rows),
so the search results of section 10 hold. On 2,000 sampled elements the run9
index returns each at score ≥ 0.9999, exactly as the run7 index; deprecated
vectors used as queries never return a deprecated row.

Bundle `rop_v2026.12_run9` on HSRN (8.7 GB): elements.parquet `4cd73b39…`,
embeddings.npy `a9bfbb25…`, embeddings.faiss `e2711934…`,
relationships.parquet `6b133b2d…`; the manifest adds `active_cdes`,
`deprecated_cdes` and `deprecated_by_source_authority`.

Manifest counts (re-packaged 2026-12-18, commit 22c9840; data files
unchanged): per-source and per-collection counts cover active elements only.
The first run9 manifest counted deprecated rows too: foundation 1,391,036
(now 1,367,961), project rows 2,970 (now 2,910) and 136 non-AMP collections
(now 95), the extra ones being the renamed PARTS and 40 malformed NINDS
"collections" from v2026.08 rows built from citation text. The manifest's
sha256 changes; the other four files keep theirs. Logs:
`logs/v2026.12/run9/` (local) and `logs/v2026.12/run9/gpu/`.
