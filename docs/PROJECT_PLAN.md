# Project Status & Execution Plan

**As of**: 18 December 2026 (plan written 5 December)
**Current release**: v2026.08 (1,329,508 elements, 7 August 2026)
**In preparation**: v2026.12, private draft (run9: 1,371,406 active elements plus 23,135 deprecated, 4,889,211 relationships, V8 search text), PR #4; see `docs/releases_reports/release_v2026.12_build_report.md`
**Main deliverable**: *Scientific Data* Data Descriptor, "Harmonized biomedical common data elements with AI embeddings for federated data integration" (draft v0, 1 October 2026)

The April 2026 version of this plan (a compressed calendar from foundation bundle to mega corpus, boutique evaluation and a methods paper in *npj Digital Medicine* or *JAMIA*) is superseded. The corpus is built and released. The work now is getting the Data Descriptor submitted and making sure the repository backs up every claim it makes.

---

## 1. Current state

### 1.1 What's done

| | Status |
|---|---|
| Releases | v2026.04 (1,328,973 elements) and v2026.08 (+535 AMP SysBio FAIRplex elements) on Hugging Face, DOI 10.57967/hf/8781 |
| Foundation | 1,326,063 elements from 9 open sources: OMOP/Athena (incl. LOINC, RxNorm, ICD-10), HPO, Mondo, NINDS-CDE, CDISC, PhenX, BIDS, DICOM, DUO |
| Project collections | 3,445 elements from 13 collections: 9 neurodegeneration programmes (2,910) + 4 AMP collections (535) |
| Anchors | 224 anchor elements in 13 themes |
| Embeddings | SapBERT (`cambridgeltl/SapBERT-from-PubMedBERT-fulltext`), mean pooling, 512-token truncation, L2-normalized, **768 dimensions** |
| Index | FAISS IVF4096,Flat, inner product, 10 probed cells by default |
| Tests | 105 automated tests |
| Manuscript | Draft v0 complete except Figure 3, its summary values, and the open items in §3 |

### 1.2 What the April plan assumed that changed

| April 2026 plan | Now |
|---|---|
| Methods paper with a boutique coverage analysis, *npj Digital Medicine* or *JAMIA* | **Data Descriptor in *Scientific Data*.** The journal does not allow results, analyses or novelty claims in this article type, so the boutique coverage analysis is out of scope for this paper (see §4) |
| ~4,000 boutique CDEs | 2,910 curated project elements in v2026.04, plus 535 AMP elements in v2026.08 |
| SapBERT at 384 dimensions | 768 dimensions; `docs/SPEC.md` and `migrations/001_rop_extension.sql` now say 768 |
| 88 anchors in 8 tiers | 224 anchors in 13 themes |
| v2026.10 imaging tier in Q4 2026 | Not released; imaging (DICOM, BIDS) is already Theme 7 of the anchors. v2026.12 is in preparation instead. See D3 in §5 |

---

## 2. Week-by-week plan to submission

Targets, not commitments. Week 3 falls over the holidays, so co-author review is given two weeks.

```
Wk 1  (Dec 7–11)    MAKE THE REPO MATCH THE MANUSCRIPT
                    ├─ Write scripts/figure3_embedding_summary.py (the manuscript
                    │  names it in Code Availability; it does not exist yet)
                    ├─ Update docs/SPEC.md §2.7 and §7.1, and
                    │  migrations/001_rop_extension.sql, from 384 to 768
                    │  dimensions; fix the stale default model in the migration
                    │  comment and the "project to 384" comment in rop/embed.py
                    ├─ Align dataset author lists: README citation (5 authors),
                    │  manifest.json (3), manuscript ref. 9 (3)
                    ├─ Confirm the PARTS collection name and focus (Table 1)
                    └─ Check anonymous download of v2026.08 from Hugging Face
                       (required for first-round review)

Wk 2  (Dec 14–18)   FIGURE 3 AND NUMBERS
                    ├─ Run figure3_embedding_summary.py on v2026.08:
                    │  a UMAP, b nearest open-vocabulary cosine per collection,
                    │  c source authorities per IVF cell, d recall of OMOP
                    │  equivalents at 10 and 64 probed cells
                    ├─ Fill every [value] in Technical Validation
                    ├─ Verify references 1–8 and 11–13 and add DOIs
                    ├─ Back up "more than 200 unique downloads per month" with
                    │  Hugging Face stats, or drop the sentence
                    └─ Re-check Table 3 sizes and checksums against the
                       published files

Wk 3–4 (Dec 21–Jan 1) CO-AUTHOR REVIEW
                    ├─ Circulate draft v1 to all authors
                    ├─ Collect affiliations and the corresponding author email
                    └─ Fix Author Contributions: several initials (e.g. KJ, HLL,
                       CAW, VE-P, AG, MW, ABS, FI, RH, MRC, LF, BB) don't match
                       anyone in the author list, and "PB" appears twice

Wk 5  (Jan 4–8)     FINALIZE AND SUBMIT
                    ├─ Incorporate author feedback
                    ├─ Decide the title (AI vs "language model"; see D1)
                    ├─ Export Figures 1–3 as separate files
                    ├─ Final check against the journal's limits: title ≤110
                    │  characters, abstract ≤170 words, ≤8 figures, ≤10 tables
                    └─ Submit through SNAPP
```

**Freeze rule until acceptance:** the manuscript describes v2026.08. Never move or delete the `v2026.08` tag on Hugging Face (commit `5f8866ee8b`); any fix goes into a new release. The manuscript should cite the tag (`revision="v2026.08"`), not a path on `main`: publishing v2026.12 at the repo root removes the `v2026.08/` folder from `main`, and the files then remain available only through the tag.

---

## 3. Manuscript open items (tracking)

From the draft's own list, plus what checking the repository turned up:

- [ ] Affiliations and corresponding author email
- [ ] PARTS collection name and focus
- [ ] Verify references 1–8 and 11–13 (compiled from memory) and add DOIs
- [ ] Align the dataset author list (manifest, README, ref. 9)
- [ ] Confirm the editor accepts "AI" in the title
- [ ] Export Figures 1 and 2 as separate files
- [x] SPEC §2.7, §7.1 and the migration: 384 → 768 dimensions (also the default model in the migration comment and the rop/embed.py comment)
- [ ] **New:** write `scripts/figure3_embedding_summary.py`; it's cited in Code Availability but missing
- [ ] **New:** Figure 3 and all `[value]` placeholders
- [ ] **New:** Author Contributions initials don't match the author list
- [ ] **New:** evidence for the download statistic

---

## 4. After submission

These don't belong in the Data Descriptor. They're candidates for a companion paper and for Forge.

1. **Boutique and collection coverage analysis** (the old §3 of this plan): match the project collections against the foundation and measure the coverage rate, gaps by domain and curator workload. Figure 3b already gives a first, descriptive view.
2. **Schema retriever** (`docs/SCHEMA_RETRIEVER.md`): a fine-tuned embedding model for Forge's schema matcher, evaluated on confirmed Forge mappings. This is a methods contribution, so it goes in a separate paper, not this one.
3. **Next release**: decide what goes into the next release and when (see D3).
4. **Response to reviewers**: an editable .docx or .tex and the per-figure files are required at revision. From the second round, data must be in a public repository that meets journal policy; Hugging Face with a DOI should qualify, but confirm.

---

## 5. Decision points

Decided since April: the embedding model (SapBERT, 768 dimensions) and the venue (*Scientific Data*, Data Descriptor).

Still open:

- **D1. Title**: keep "AI embeddings" or fall back to "language model embeddings". Decide by Week 5.
- **D2. Dataset author list**: which authors does the Hugging Face dataset citation (ref. 9) carry? Decide in Week 1 so the README, the manifest and the manuscript agree.
- **D3. Next release timing**: the ROADMAP's v2026.10 imaging tier hasn't shipped. v2026.12 is built as a private draft (PR #4). Decide whether to publish it before submission or hold it so reviewers see a stable target; either way the manuscript cites the `v2026.08` tag.
- **D4. Companion paper**: is the coverage analysis or the schema retriever a separate paper, and who leads it?
- **D5. Licensing for derived models**: the data is CC BY-NC 4.0. Decide whether models trained on RoP (for example the schema retriever) may ship outside DataTecnica.
