# Schema retriever: fine-tuning a Magneto-style model on RoP

**Status:** proposal, not started.
**Consumer:** Forge's schema matcher (`forge_inference.retrieval` in the Forge repo).

## Goal

Train an embedding model ("retriever") for schema matching using `DataTecnica/RoP_biomedical`, following the Magneto approach. Forge loads the trained model by name. This repo owns the data prep, training and evaluation.

## Background: Magneto

Links: [paper](https://arxiv.org/html/2412.08194v2) · [model](https://huggingface.co/vida-nyu/magneto-schema-retriever-gdc) · [code](https://github.com/VIDA-NYU/magneto-matcher)

- **Pipeline:** a retriever picks the top-k candidate target columns for each source column (k=20), then an LLM reranks them.
- **Retriever:** `all-mpnet-base-v2` (110M parameters, 768 dimensions, sentence-transformers).
- **Fine-tuning:** per target schema, with triplet loss on synthetic data. An LLM writes alternative column names and synonym values for each target column.
- **Serialization:** each column is its name, type and about 10 sample values.
- **Where the gain comes from:** the paper says the untuned retriever does much worse; the improvement comes from the fine-tuning.
- **The published checkpoint** is tuned on GDC, 736 cancer genomics columns. That's off-domain for us: Forge's targets are neurodegeneration CDEs, and Forge is domain-agnostic.

## What Forge does today (the shape the model must fit)

| | |
|---|---|
| Pipeline | Hybrid score: 0.6 × embedding cosine + 0.4 × TF-IDF. Returns the top 15, which Claude then reranks (`harmonisation_ai.match_fields_batch`). |
| Model | `RetrievalConfig.embedding_model = "all-MiniLM-L6-v2"`, loaded with `SentenceTransformer(name)` |
| Query text | `f"{source_name} {source_description}"`: the source column header, plus a data-dictionary description if there is one. No sample values today, though adding them is on the table. |
| Document text (per CDE) | name, description, alternate names and allowed values, joined with spaces, in that order (`TextProcessor.build_text_from_dict`) |
| Integration | One line: set `embedding_model` to this model's HF id or path |

**Train for this shape:** query = a short, often abbreviated header (plus an optional description or values); document = CDE name, description, aliases and values.

## What's in RoP_biomedical

The parquet has 1.33M rows in one train split. It's a catalogue of data elements, not matching pairs: `canonical_concept_id` never links two `source_authority` values (0 shared concepts), so there are no "source column → target" pairs.

| Source | Rows | Content | Use |
|---|---|---|---|
| OMOP | 1.20M (90%) | Drug, genomic and other vocabulary concepts | Exclude, or keep a sample as negatives |
| NINDS-CDE, PhenX, CDISC, HPO, Mondo, DICOM, BIDS, DUO | ~126k | Code or name, description, often `values`, sometimes `alternate_names`. Example: `OverTheCounterMedCurntTakeInd` → "Indicator related to whether the participant/subject is currently taking over-the-counter medications" | Main training source: abbreviated name ↔ meaning |
| DataTecnica-boutique | 2,910 (`reviewed`) | Real study column names with descriptions, e.g. `rsft1` → "Right Shoulder Flexion (1)". `item` is empty; the name is in `source_code`. Collections are in `member_of_collections` (CARD-PathND, Answer-ALS). | The most valuable subset, because it's in our domain. Watch for leakage (see the evaluation step). |
| `alternate_names` | ~54k non-OMOP rows | Synonyms, pipe-separated | name ↔ synonym pairs |

## Plan

### 1. Evaluation (first; nothing ships without it)

- **Test set:** confirmed source-column → CDE matches exported from Forge. Each submission's `harmonization.json` has a `column_mapping` of source column → CDE. Ask Pietro for an export, together with the target schema's CDE table (Item, Description, AlternateItemNames, Values).
- **Metrics:** recall@15 (is the right CDE among the candidates Claude sees) and MRR, with documents built as described above.
- **Baselines:** `all-MiniLM-L6-v2`, `all-mpnet-base-v2` and `vida-nyu/magneto-schema-retriever-gdc`. Score each with and without sample values in the query.
- **Leakage:** hold out the CARD-PathND boutique rows, and any collection that overlaps the test schemas, from training.

If the baselines already put the right CDE in the top 15 almost every time, the retriever isn't the bottleneck. Stop there and report.

### 2. Pairs from RoP (non-OMOP only)

- (code or name) ↔ (name, description, alternate names, values), in the CDE document format.
- Name ↔ each alternate name.
- For boutique rows, use `source_code` as the query side.
- Deduplicate. Drop rows whose description just repeats the name.

### 3. Fine-tune

- **Starting points:** the Magneto GDC checkpoint and plain `all-mpnet-base-v2`; compare the two.
- **Training:** sentence-transformers with `MultipleNegativesRankingLoss` (in-batch negatives), a few epochs.
- **Optional:** mine hard negatives from the same NINDS or PhenX collection.

### 4. Optional per-schema step (pure Magneto)

- For a given Forge schema, have an LLM (Haiku) generate about 3 renamed variants and synonym values per CDE.
- Fine-tune briefly on top of step 3.
- Only do this if step 3 still misses often.

### 5. Ship

- Publish the best model as a plain sentence-transformers model (private HF repo or an artifact).
- **Report:**
  - recall@15 and MRR against the baselines;
  - model size and encode speed (MiniLM is about 90 MB and 384 dimensions; MPNet is about 420 MB and 768 dimensions, roughly 5× slower to encode).
- Forge switches over only if the model clearly beats MiniLM on the test set.

## Constraints

- **No custom code in the model:** Forge must load it with `SentenceTransformer(name)` unchanged.
- **Licensing:** the dataset is CC-BY-NC (see `LICENSE-DATA` and `LICENSE-COMMERCIAL-USE.txt`). Confirm the model's licence follows from those before shipping it outside DataTecnica.
- **This is about accuracy, not speed:** in Forge, end-to-end matching time is dominated by the Claude reranking calls, not retrieval. A better retriever pays off in accuracy (the right CDE in the top 15) and possibly in fewer candidates per call.
