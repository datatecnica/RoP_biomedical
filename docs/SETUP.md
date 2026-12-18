# RoP Build Environment Setup

How to set up a machine to develop RoP and build a release. Release builds
have two parts: CPU stages that run locally, and embedding/indexing stages
that need a GPU.

## Local environment

Python 3.10 or later.

```bash
git clone https://github.com/datatecnica/RoP_biomedical.git
cd RoP_biomedical
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,ingest]"
```

Dependencies and their versions are in `pyproject.toml`.

## Tests

```bash
python -m pytest tests/ -q
```

Five test files: `test_validate.py` (schema and validation), `test_ingest.py`,
`test_raw.py` (raw layer readers), `test_equivalence.py` and
`test_security.py`. 105 tests at the time of writing.

## Inputs that are not downloaded automatically

The `download` stage fetches HPO, Mondo, DUO, BIDS, CDISC and PhenX. The
other inputs must be put in `data/sources/` by hand (this folder is
gitignored):

| Input | Location | Notes |
|---|---|---|
| Athena (OMOP vocabularies) | `data/sources/athena/` | Download from athena.ohdsi.org with your own account; licence-free vocabularies only. Not redistributable in raw form |
| NINDS CDE export | `data/sources/ninds_cde/` | CSV export from the NINDS CDE catalogue |
| Project items (DataTecnica collections) | see `scripts/ingest_boutique_cdes.py` | Confidential, never committed |
| Previous release | `data/sources/rop_v2026.08/v2026.08/` | Used for rows carried over (AMP, DUO) and for the comparison in the `profile` stage |

The `inputs` stage records the size and SHA-256 of every input file, and the
commit of every cloned repository, in `inputs.json`. The build report of each
release lists the exact inputs used (for v2026.12:
`docs/releases_reports/release_v2026.12_build_report.md`).

## Building a release

### CPU stages (local, ~12 min)

```bash
python scripts/build_release.py --version 2026.12
```

This runs inputs, download, raw, normalize, loinc6, edges, dedup, boutique,
carryover, merge, relationships, validate and profile. Data goes to
`runs/v2026.12/<run_id>/`, logs to `logs/v2026.12/<run_id>/` (`build.log`,
`findings.jsonl`, `summary.json`). Use `--stages` to run a subset and
`--resume` to reuse per-source outputs that exist.

### GPU stages (~16 min on an A100)

`scripts/build_release_gpu.py` encodes every element with SapBERT, builds the
FAISS index and packages the bundle (`scripts/package_release.py`).
`--search-text two_view` selects the two-view search text used for v2026.12.

We run it on the NYU HSRN Kubernetes cluster:

| | |
|---|---|
| Context / namespace | `hsrn` / `data-gatherer` |
| Volume | PVC `rop-pvc`, mounted at `/work` |
| Pod spec | `deploy/k8s/release_gpu.yaml` (A100 80GB, `python:3.12-slim`; GPU pods must not run as root) |
| File transfer | `deploy/k8s/push.sh` (20 MB chunks, SHA-256 check) |

```bash
kubectl --context hsrn -n data-gatherer apply -f deploy/k8s/release_gpu.yaml
deploy/k8s/push.sh <local file> rop-release-gpu:/work/<path>
kubectl --context hsrn -n data-gatherer exec rop-release-gpu -- <command>
kubectl --context hsrn -n data-gatherer delete pod rop-release-gpu   # when done
```

The Python environment with torch, FAISS and sentence-transformers lives on
the volume at `/work/venv`.

## Repository and workflow

- Code: <https://github.com/datatecnica/RoP_biomedical> (public). Work on a
  branch and merge through a pull request.
- Bundles: <https://huggingface.co/datasets/DataTecnica/RoP_biomedical>; see
  `docs/DISTRIBUTION.md`.
- Run `python3 scripts/security_screen.py` before every push.
