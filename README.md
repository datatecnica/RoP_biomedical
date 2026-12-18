---
license: other
license_name: cc-by-nc-4.0-data-agplv3-code
license_link: https://creativecommons.org/licenses/by-nc/4.0/
task_categories:
- feature-extraction
language:
- en
tags:
- biomedical
- harmonization
- common-data-elements
- ontology
- FAIR
- interoperability
- AI-readiness
- genomics
- clinical-data
- neurodegeneration
- OMOP
- LOINC
size_categories:
- 1M<n<10M
pretty_name: "RoP - Biomedical Reference of Parameters"
configs:
- config_name: default
  data_files:
  - split: train
    path: "v2026.08/elements.parquet"
---

# RoP — Biomedical Reference of Parameters

> *One CDE set to rule them all...*

[![License: CC-BY-NC-4.0](https://img.shields.io/badge/Data-CC--BY--NC--4.0-blue.svg)](https://creativecommons.org/licenses/by-nc/4.0/)
[![License: AGPL-3.0](https://img.shields.io/badge/Code-AGPL--3.0-green.svg)](https://www.gnu.org/licenses/agpl-3.0)
[![DOI](https://img.shields.io/badge/DOI-10.57967%2Fhf%2F8781-blue.svg)](https://doi.org/10.57967/hf/8781)

**📋 Interested in help using RoP?** → **[Submit Interest Form](https://docs.google.com/forms/d/e/1FAIpQLSfo9btfS1FxrptzAXWAMUT9bfkEJUEL0Swmg3jkEBIncGbI4A/viewform)** ← Start here

---

## Executive Summary

**RoP decreases activation energy in biomedical research by accelerating progress past the biggest bottlenecks ... data wrangling, interoperability and AI-readiness.**

Right now, multi-cohort studies spend months (often years) manually mapping variables—PPMI calls it "MoCA Total Score," NACC calls it `MOCATOTS`, ADNI calls it `MOCA`. Same assessment, zero automatic compatibility. Multiply this by 500 variables across 10 cohorts, and you're looking at **person-years of manual mapping** before analysis even starts.

**RoP provides 1.33 million pre-harmonized Common Data Elements (CDEs)** (1,329,508 in v2026.08), organized around **13 themes** covering every layer of biomedical data—from individual identity and clinical phenotypes to genomics, imaging, governance, and resource catalogs. Built on the licence-free OMOP/Athena vocabularies (LOINC, RxNorm and others), HPO, Mondo, NINDS-CDE, PhenX, CDISC and more. Tag your variable with a RoP ID once and it lines up with every other dataset tagged the same way.

**This isn't aspirational.** RoP is used with Forge (a separate DataTecnica product) by collaborators in large federated open science initiatives.

**The work behind RoP:** Weeks of planning, one weekend of compute, decades of experience dealing with biomedical data harmonization challenges. The v2026.04 release represents 6+ person-years of expert harmonization work, distilled into a 7.8 GB download.

**What makes this different:**
- **Living collection** — releases about every four months with new vocabularies, collections, and improvements (not static PDFs)
- **AI-powered** — semantic embeddings for CDE matching, used by The Forge platform
- **FAIR by design** — Findable (DOI-versioned), Accessible (open download), Interoperable (cross-vocab mappings), Reusable (full build reproducibility)
- **Community-governed** — human-in-the-loop validation ensures quality at scale

**Technical depth:** 1.39 million common data model components harmonized into 1.33 million interoperable data elements, each with a SapBERT embedding and searchable through a FAISS index with 4,096 cells. Likely all the data points you'll ever need for interoperability and AI-readiness in biomedical research, with a particular focus on neurodegeneration.

![RoP v2026.04 Summary](docs/rop_v2026.04_summary.png)

---

## What Makes RoP Different

**Most CDE projects are static PDFs.** A committee meets, agrees on definitions, publishes a table, and hopes the field adopts it. Updates take years. Interoperability is aspirational.

**RoP is an AI-powered, FAIR-compliant, governed data infrastructure.** Not another CDE table — a **living semantic ecosystem** that:

### 🔗 **Integrates 1.33 Million CDEs Across Many Standards**

RoP unifies definitions from major open biomedical vocabularies — **OMOP (LOINC, RxNorm and other licence-free Athena vocabularies), HPO, Mondo, NINDS-CDE, PhenX, CDISC, DICOM, BIDS, DUO** — into a single harmonized reference. No more choosing between standards: RoP preserves cross-vocabulary mappings as first-class data.

**Example:** Looking for Parkinson's disease and its assessments? RoP holds, side by side:
- HPO: `HP:0001300` (Parkinsonism)
- Mondo: `MONDO:0005180` (Parkinson disease)
- Project items: `CARD-PathND:moca_total_score`, `AMP-PD:moca_total_score` (MoCA total score)

The RoP identifier (`rop_id`) is built from the source accession (e.g. `OMOP:LOINC:8480-6`, `HP:0001250`, `NINDS:C00001`, `CARD-PathND:moca_total_score`), so a tag always points back to the source. In v2026.08 `rop_id` is filled only for project rows.

### 🤖 **AI-Powered Semantic Matching**

RoP ships with **SapBERT embeddings** for all 1.33M CDEs — 768-d vectors from SapBERT (`cambridgeltl/SapBERT-from-PubMedBERT-fulltext`, PubMedBERT fine-tuned on UMLS synonyms), mean-pooled and L2-normalised. Forge (a separate DataTecnica product) uses these embeddings to:

1. **Suggest matches:** Upload "MoCA Total Score" → Forge suggests related CDEs across NACC, NINDS-CDE, PhenX and project collections
2. **Catch errors:** Flag likely unit mismatches, implausible value ranges, consent code violations
3. **Support curation:** Human-in-the-loop review of every suggested match

**No manual crosswalks. No months of expert panels. Just upload your data dictionary and let AI + human review handle the rest.**

### 🛡️ **Governed at Ingest Time via The Forge**

RoP integrates with [**DataTecnica's The Forge**](https://datatecnica.com/) — a separate governance platform that **enforces** RoP conformance when data enters your system (not "after the paper is published").

**Forge workflow:**
1. Data team uploads cohort file
2. Forge matches variables to RoP IDs using semantic embeddings
3. Curator reviews AI suggestions, approves/corrects mappings
4. Forge validates: consent codes (DUO), value ranges, required fields
5. Non-compliant data gets **blocked at ingest** with specific error messages
6. Approved data flows into your analysis pipeline, **pre-harmonized**

**This is what "governance" actually means:** Automated quality checks + human oversight + enforced standards.

### 📊 **FAIR by Design**

RoP bundles are **Findable, Accessible, Interoperable, Reusable** out of the box:

- **F**indable: releases on Hugging Face with a DOI (`10.57967/hf/8781`) and a git tag per version
- **A**ccessible: Open download (CC-BY-NC-4.0), no paywalls, no restricted vocabularies
- **I**nteroperable: Parquet format, FAISS index, semantic embeddings, cross-vocab xrefs
- **R**eusable: AGPLv3 code, full build scripts, SHA256 checksums, reproducible pipelines

**FAIR isn't a checklist — it's the architecture.** Every RoP release includes machine-readable provenance (`manifest.json`), cryptographic integrity checks, and full build reproducibility scripts.

### 🔄 **Continuously Growing, Versioned Releases**

**Traditional CDEs:** Committee publishes v1.0 in 2020 → Errata in 2022 → Maybe v2.0 in 2025

**RoP:** A release about every four months (v2026.04 in May 2026, v2026.08 in August 2026, ...) with:
- New vocabularies (e.g., SNOMED-free alternatives, emerging ontologies)
- New collections (GP2, CARD, Answer ALS → your project next; v2026.08 added 535 AMP SysBio FAIRplex CDEs)
- Improved search text and embeddings
- Bug fixes, schema migrations, governance updates

**Pin the version in your methods section** (`RoP v2026.08`) for reproducibility. Upgrade when you're ready.

**In preparation:** v2026.12 (not yet released) will add `relationships.parquet`, keep removed elements as deprecated rows, and use a new search text for the embeddings.

### 🧬 **Multi-Modal & Multi-Scale**

RoP covers **every layer of biomedical data** in 13 themes:

| What | Examples | RoP Theme |
|------|----------|-----------|
| **Clinical phenotypes** | Diagnoses, symptoms, drugs, lab tests | 12 (Clinical Concepts) |
| **Genomics** | Assay types, platforms, pipelines, variants | 6 (Omics) |
| **Imaging** | DICOM tags, BIDS metadata, scanner parameters | 7 (Imaging) |
| **Biosample** | Tissue types, cell lines, anatomical sites | 5 (Biosample) |
| **Assessments** | MoCA, UPDRS, MMSE, CDR instruments | 8 (Clinical Instruments) |
| **Governance** | Consent codes, data use, sharing controls | 9 (Governance) |
| **Meta-analysis** | GWAS summary stats, PCA loadings | 11 (Summary Statistics) |
| **Discoverability** | Study catalogs, resource metadata | 13a (Resources) |

**Cross-modal integration is built-in:** Link imaging scans (Theme 7) → genomic assays (Theme 6) → clinical diagnoses (Theme 12) → biosample provenance (Theme 5) using common individual IDs (Theme 1).

**Beyond biomedicine:** The harmonization pattern (AI-assisted HitL + federated governance + versioned schemas) transfers cleanly to other verticals. Applications underway with collaborators in **stock trading** (social data + market integration) and **motorsports** (safety, performance, marketing integration).

---

## The Problem RoP Solves

**You spend 6 months harmonizing data that should have been compatible from day one.**

Every biomedical consortium faces this:
- PPMI calls it "MoCA Total Score"
- NACC calls it `MOCATOTS`
- ADNI calls it `MOCA`
- Your site calls it `moca_total`

Same assessment, four different variable names, no automatic way to merge them. Multiply this by 500 variables across 10 cohorts, and you're looking at **person-years of manual mapping** before analysis even starts.

**RoP fixes this:** Map your `moca_total` once to the MoCA total score anchor (`MoCA_TotalScore`, defined in `data/anchors/`) and to the matching RoP elements, such as `CARD-PathND:moca_total_score`. Every study mapped the same way is then compatible with yours.

---

## Who Made This & Why

**Primary Authors:** Pietro Marini, Alan Long, Hirotaka Iwaki, Mike Nalls, Dan Vitale

**Organization:** [DataTecnica](https://datatecnica.com)

**Collaborators:** Mette Peters, Hampton Leonard, Andy Henrie, Amara Alexander, Elise Marsan, Yang Fann, Mark Cookson, Cornelis Blauwendraat, Andy Singleton, Huw Morris, Tim Hohman, Sara Biber, John Crary, Syed Shah, Brittany Dugger, David Gutman, Chris Morris, Pat Brannelly, Lietsel Jones, Mat Koretsky, Cole Tindall, Mukta Phatak, Zane Jaunmuktane, Mimi Tambi, Brandon Jernigan, Terri Thompson, Mike Karlovich, Kurt Farrell, and many more... **CDEs are a community effort.**

**The "Why":**

We want to accelerate the biomedical research community. Let's make research as FAIR as possible.

We built RoP to solve this for ourselves. We're releasing it **open source for non-commercial use (AGPLv3 + CC-BY-NC-4.0)** because the biomedical community needs a shared CDE reference that:

1. **Works today** (not after the next committee meeting)
2. **Enforces adoption** (via Forge validation at ingest)
3. **Grows continuously** (a release about every four months, not 5-year cycles)
4. **Distributes freely** (no SNOMED/MedDRA/CPT fees)
5. **Leverages AI** (semantic embeddings, not keyword search)
6. **Implements FAIR** (as infrastructure, not aspiration)

---

## Quick Start

### I'm a Biomedical Researcher (Not a Programmer)

**You don't need to code to use RoP.** Here's how to get started:

1. **[Submit Interest Form](https://docs.google.com/forms/d/e/1FAIpQLSfo9btfS1FxrptzAXWAMUT9bfkEJUEL0Swmg3jkEBIncGbI4A/viewform)** --> Let's figure out how we can help you with your project(s)
2. **We'll help you map your data dictionary to RoP CDEs** using The Forge platform (a separate DataTecnica product; AI-assisted, human-validated)

**Found an error or need a new CDE?** Use the **[Schema Feedback Form](https://docs.google.com/forms/d/1AMvVxiTCRVtiqchtzG3hzMo0p2ix81muvJIYdcV4axw/edit?usp=sharing_eip&ts=69fe1129)** to report corrections or suggest additions.

**No downloads, no command line, no setup required.** The Forge handles everything.

**Example workflow:**
- Upload your data dictionary (Excel/CSV)
- AI suggests matches: "Your `moca_total` → MoCA total score"
- Expert reviews AI suggestions
- Download harmonized mapping → apply to your cohort
- Done. Now interoperable with other studies mapped to RoP.

---

### I'm a Data Scientist or Developer

### Download Pre-built Bundle (Recommended)

**Hugging Face** (`DataTecnica/RoP_biomedical`). Pin a release with `revision`:
```bash
pip install huggingface_hub
python3 -c "
from huggingface_hub import hf_hub_download
for f in ['elements.parquet', 'embeddings.npy', 'embeddings.faiss', 'manifest.json']:
    hf_hub_download('DataTecnica/RoP_biomedical', f'v2026.08/{f}', repo_type='dataset',
                    revision='v2026.08', cache_dir='./rop_bundle')
"
```

Or with the CLI:
```bash
hf download DataTecnica/RoP_biomedical --repo-type dataset --revision v2026.08 \
  --include "v2026.08/*" --local-dir ./rop_bundle
```

v2026.04 and v2026.08 sit in folders named after the release. From v2026.12
the files are at the repo root and each release is a git tag, so the path
becomes `elements.parquet` with `revision='v2026.12'`. The older releases stay
available at their tags. See [`docs/DISTRIBUTION.md`](docs/DISTRIBUTION.md).

### Build from Source (Reproducible)

Requires: Python 3.10+. The embedding stage needs a CUDA GPU. Each user must
download the OMOP vocabularies from [Athena](https://athena.ohdsi.org) with
their own login; they are not redistributed in raw form.

```bash
git clone https://github.com/datatecnica/RoP_biomedical.git
cd RoP_biomedical
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,ingest]"

# CPU stages (~12 min): download, normalize, dedup, merge, validate
python scripts/build_release.py --version 2026.12

# GPU stages (~16 min on an A100): embed, index, package
python scripts/build_release_gpu.py --version 2026.12 --run-dir ... --log-dir ... \
  --vectors-dir ... --out ... --search-text two_view
```

See [`docs/SETUP.md`](docs/SETUP.md) for the inputs to place by hand and the
full options.

---

## What's Inside: The Bundle

```
v2026.08/
├── elements.parquet         1,329,508 CDEs
├── embeddings.npy           SapBERT 768-dim vectors, one per element
├── embeddings.faiss         FAISS IVF index (4,096 cells)
└── manifest.json            SHA256 checksums + metadata
```

Sizes for v2026.04: elements.parquet 151 MB, embeddings.npy 3.9 GB,
embeddings.faiss 3.9 GB. From v2026.12 the bundle also has
`relationships.parquet`.

**Verify integrity after download:**
```bash
sha256sum -c <(jq -r '.files | to_entries[] | "\(.value.sha256)  \(.key)"' manifest.json)
```

---

## Real-World Use Cases

### 1. **Harmonize Multi-Cohort Studies**
Map your 500 variables to RoP IDs → merge data from PPMI, ADNI, NACC, Answer ALS with zero manual crosswalks.

### 2. **Build a FAIR Data Catalog**
Use Theme 13a (Resources) to tag studies with standardized metadata: sample size, modalities, consent codes, FAIR scores.

### 3. **Enforce Consent & Governance**
Use Theme 9 + Forge to block data uploads that violate DUO consent codes or sharing restrictions — **before** data enters your system.

### 4. **Run Meta-Analyses Faster**
Theme 11 (Summary Stats) harmonizes GWAS covariates across cohorts: no more "which ancestry PCs did they use?" guesswork.

### 5. **Link Multi-Modal Data**
Connect genomics (Theme 6) + imaging (Theme 7) + clinical phenotypes (Theme 12) with common individual IDs (Theme 1).

---

## Integration with The Forge

**RoP + Forge = Governed, AI-Assisted Data Pipelines**

- **RoP** = The reference standard (1.33M harmonized CDEs)
- **[The Forge](https://datatecnica.com/forge)** = The enforcement layer (validates, matches, curates)

**Forge uses RoP to:**
1. Match your variables to RoP IDs using semantic embeddings (AI)
2. Vet matches via human-in-the-loop curation (governance)
3. Validate consent codes, value ranges, required fields (FAIR)
4. Block non-compliant data at ingest (enforcement)
5. Grow RoP with approved project collections (continuous improvement)

**[Submit Interest Form](https://docs.google.com/forms/d/e/1FAIpQLSfo9btfS1FxrptzAXWAMUT9bfkEJUEL0Swmg3jkEBIncGbI4A/viewform) to discuss Forge integration for your project.**

---

## The 13 Themes (224 Anchor CDEs)

Anchors are CDE definitions in `data/anchors/` (224 anchors in 15 files). They are not rows of the bundle. The example names below are anchor names.

| Theme | Coverage | Anchors | Example CDEs |
|-------|----------|---------|--------------|
| **1. Identity** | Individual IDs, aliases, external linkages | 3 | `IndividualID`, `IndividualAliases` |
| **2. Time** | Visit dates, age, years from diagnosis | 7 | `VisitDate`, `AgeAtVisit`, `YearsFromEnrollment` |
| **3. Sex** | Chromosomal, assigned-at-birth, gender identity | 3 | `ChromosomalSex`, `GenderIdentity` |
| **4. Ancestry & Pedigree** | Race/ethnicity, genetic ancestry, family structure | 18 | `RaceOMB`, `GeneticAncestry`, `FamilyID` |
| **5. Biosample** | Sample types, anatomy, cell types | 20 | `BiosampleID`, `TissueType`, `AnatomicalSite` |
| **6. Omics** | Assay methods, platforms, pipelines | 22 | `LOINCComponent`, `SequencingPlatform` |
| **7. Imaging** | DICOM/BIDS metadata, scanner parameters | 14 | `ImagingModality`, `FieldStrength`, `DICOMSeriesUID` |
| **8. Clinical Instruments** | MoCA, UPDRS, MMSE, CDR | 13 | `MoCA_TotalScore`, `UPDRS_PartIII` |
| **9. Governance** | Consent codes, sharing controls | 27 | `DUOConsentCode`, `ReshareAllowed` |
| **10. Data Assets** | File URIs, formats, checksums | 15 | `DataAssetURI`, `FileFormat`, `SHA256Checksum` |
| **11. Summary Stats** | GWAS, PCA, meta-analysis metadata | 27 | `GWAS_PValue`, `PCA_PC1Loading` |
| **12. Clinical Concepts** | Diagnoses, drugs, labs, procedures | 13 | `ClinicalConceptCode` (OMOP backbone) |
| **13a. Resources** | Study catalogs, repository metadata | 26 | `StudySampleSize`, `ResourceFAIRScore` |
| **13b. Collections** | Project-specific CDE bundles | 16 | `CollectionID`, `MemberCDECount` |

**Total: 1,329,508 elements in v2026.08** (harmonized CDEs from the open vocabularies, project collections and AMP). The 224 anchors are not counted: they are not rows of `elements.parquet`.

---

## Vocabulary Inclusion Policy: Open Distribution Only

RoP includes **only vocabularies that allow free redistribution** (CC-BY, CC0, Apache-2.0, public domain).

**✅ Included (open):**
Licence-free Athena vocabularies (e.g. LOINC, RxNorm, NDC, dm+d, NAACCR, ICD10PCS, HCPCS, VANDF, HemOnc, OMOP Genomic); PhenX, Mondo, CDISC, HPO, NINDS-CDE, DICOM, BIDS, DUO; DataTecnica project collections (GP2, CARD-PathND, NACC, PART, ASAP, BDR, BDSA, SEA-AD, Answer ALS); AMP.

**❌ Excluded (commercial licenses):**
SNOMED CT, MedDRA, CPT-4, UMLS CUIs — these are not redistributed. RoP can cross-reference their IDs when upstream sources (NINDS-CDE, OMOP) provide mappings, but no commercial vocabulary *content* ships in RoP bundles.

This prioritizes **redistributability** over **maximal coverage**. Users with SNOMED/MedDRA licenses can layer them onto RoP in their own deployments.

---

## Documentation

| Resource | Description |
|----------|-------------|
| [`docs/SPEC.md`](docs/SPEC.md) | Full interoperability contract specification |
| [`docs/ANCHORS.md`](docs/ANCHORS.md) | 224 anchor CDE reference with rationale |
| [`docs/GOVERNANCE.md`](docs/GOVERNANCE.md) | Forge governance model + contribution workflow |
| [`docs/DISTRIBUTION.md`](docs/DISTRIBUTION.md) | GitHub + Hugging Face: layout, tags, publishing, downloading |
| [`docs/ROADMAP.md`](docs/ROADMAP.md) | Historical project plan (early roadmap) |
| [`docs/SETUP.md`](docs/SETUP.md) | Build environment and release build |

---

## Citation

```bibtex
@dataset{rop_v202604,
  author       = {Marini, Pietro and
                  Long, Alan and
                  Iwaki, Hirotaka and
                  Nalls, Michael A. and
                  Vitale, Dan},
  title        = {RoP v2026.04 - Biomedical Reference of Parameters},
  year         = {2026},
  publisher    = {Hugging Face},
  doi          = {10.57967/hf/8781},
  url          = {https://huggingface.co/datasets/DataTecnica/RoP_biomedical}
}
```

---

## License

- **Data** (CDEs, embeddings): **CC-BY-NC-4.0** — Free for non-commercial use with attribution
- **Code** (Python, scripts): **AGPLv3** — Open source, copyleft

**Commercial Use:** Requires separate licensing. Contact **info@datatecnica.com** for commercial terms.

**Attribution:**
> This work uses RoP (Biomedical Reference of Parameters) v2026.04,
> © 2026 Dan Vitale, Pietro Marini, Michael A. Nalls (DataTecnica),
> licensed under CC-BY-NC-4.0 (data) + AGPLv3 (code).
> https://doi.org/10.57967/hf/8781

---

## Community & Support

- **📋 Interest Form:** [Start here](https://docs.google.com/forms/d/e/1FAIpQLSfo9btfS1FxrptzAXWAMUT9bfkEJUEL0Swmg3jkEBIncGbI4A/viewform) (Forge integration, questions, use cases)
- **✏️ Schema Feedback:** [Corrections & Additions Form](https://docs.google.com/forms/d/1AMvVxiTCRVtiqchtzG3hzMo0p2ix81muvJIYdcV4axw/edit?usp=sharing_eip&ts=69fe1129) (report issues, suggest new CDEs)
- **🐛 Bug Reports:** [GitHub Issues](https://github.com/datatecnica/RoP_biomedical/issues)
- **📧 Email:** info@datatecnica.com

**Governance:** All proposals (new anchors, sources, vocabularies) reviewed via Forge's human-in-the-loop workflow. See [`docs/GOVERNANCE.md`](docs/GOVERNANCE.md).

---

## Acknowledgments

RoP builds on work from:
- **NIH CARD** (Center for Alzheimer's and Related Dementias)
- **GP2** (Global Parkinson's Genetics Program)
- **NACC** (National Alzheimer's Coordinating Center)
- **Answer ALS**, **SEA-AD**, **ADSP-PHC**, **ASAP**, **BDR**, **BDSA**, **PART** through their connection with the Path-ND Consortium by the 10,000 Brains Project

Upstream standards: OHDSI (OMOP), Regenstrief (LOINC), Monarch Initiative (HPO, Mondo), NIH (NINDS-CDE, PhenX), CDISC, GA4GH (DUO), DICOM, BIDS.

**Special recognition:** We are deeply grateful to the **National Library of Medicine (NLM)** for their decades of foundational work in biomedical informatics and vocabulary development. NLM's efforts (including UMLS, MeSH, RxNorm, and countless other standards) have been instrumental in making semantic interoperability possible. We would be honored if any of our harmonization work could contribute back to NLM's mission in any way.

---

Foundational concepts for this work are based on this preprint (Long et al 2024, https://pubmed.ncbi.nlm.nih.gov/39484274/) hopefully in press very soon.

---

**Built with 🔨 by DataTecnica | [datatecnica.com](https://datatecnica.com)**
