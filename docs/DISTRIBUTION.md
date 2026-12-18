# RoP Distribution

RoP is distributed through two channels: code and documentation on GitHub,
release bundles on Hugging Face.

| | Published | In preparation |
|---|---|---|
| Latest release | v2026.08 (1,329,508 elements), in folder `v2026.08/` | v2026.12, private draft (PR #4); to be published at the repo root with tag `v2026.12` |

## Channel 1: GitHub (code and docs)

**Repository:** <https://github.com/datatecnica/RoP_biomedical>

What goes in git:
- Python code (`rop/`, `scripts/`, `tests/`)
- Anchor JSON files (`data/anchors/`)
- Documentation (`docs/`, `README.md`), including build reports in `docs/releases_reports/`
- Configuration (`pyproject.toml`, `deploy/k8s/`)

What never goes in git (`.gitignore`, checked by `scripts/security_screen.py`):
- Files over 50 MB
- Source downloads (`data/sources/`) and raw snapshots (`data/raw/`), including
  the Athena vocabularies, which we may not redistribute in raw form
- Build outputs (`runs/`, `output/`) and bundles (`dist/`)
- Project items (`data/boutique/`), confidential
- Credentials and tokens

Release work happens on a branch and is merged through a pull request.

## Channel 2: Hugging Face (release bundles)

**Repository:** <https://huggingface.co/datasets/DataTecnica/RoP_biomedical>
(dataset, public, not gated)

### Layout and versions

From v2026.12 the release files sit at the repo root, as Hugging Face expects:
`main` always holds the latest release, and each release is a git tag on the
commit that published it. A tag never moves, so `revision="v2026.12"` always
returns the files as released, including that release's dataset card.

| Release | Tag → commit | Paths inside the tag |
|---|---|---|
| v2026.04 | `v2026.04` → `c53e49f567` | `v2026.04/…` |
| v2026.08 | `v2026.08` → `5f8866ee8b` | `v2026.04/…`, `v2026.08/…` |
| v2026.12 | `v2026.12` (on publication) | root |

v2026.04 and v2026.08 were published as folders. The v2026.12 commit removes
those folders from `main`; they stay available through their tags (see
"Downloading").

Files per release:
- `elements.parquet`: the element table. From v2026.12 it also holds the
  elements of the previous release that are gone, as deprecated rows
  (`is_active` false, `replaced_by_rop_id`, reason in `metadata_`), after the
  active rows
- `embeddings.npy`: one 768-d vector per row of `elements.parquet`, same
  order, deprecated rows included
- `embeddings.faiss`: FAISS index of the active rows only. Its ids are row
  numbers of `elements.parquet`, not `rop_id`s: read the table in file order
  (pandas and pyarrow do; in DuckDB use `file_row_number=true`) and take the
  `rop_id` of row *i*
- `relationships.parquet`: source relationships, verbatim (from v2026.12)
- `manifest.json`: version, row counts (per source and per collection: active
  elements only; deprecated rows counted apart), embedding model and search text,
  SHA-256 of every file

The README's YAML header holds a `configs` block that tells the dataset viewer
and `load_dataset` which files to show: from v2026.12, `elements` (default)
and `relationships`, both at the root. Without it the viewer picks the first
Parquet file it finds; that once made it show v2026.04 after v2026.08 had
been published. `pretty_name` carries no version.

### DOI

The DOI `10.57967/hf/8781` was minted by Hugging Face (Settings → Generate
DOI; prefix 10.57967, registered with DataCite). It is not a Zenodo DOI.

## Publishing a release

1. Build and package (see "Build from source" below); check the build report
   and `manifest.json`.
2. Log in with a token that has write access (read tokens get 403):
   ```bash
   hf auth login
   ```
3. In one commit: upload the bundle to the root, the updated dataset card
   (configs pointing at the root files, an "Older releases" section), and, for
   v2026.12 only, delete the `v2026.04/` and `v2026.08/` folders. With
   `huggingface_hub`:
   ```python
   from huggingface_hub import HfApi, CommitOperationAdd, CommitOperationDelete
   ops = [CommitOperationAdd(f, f"dist/rop_v2026.12/{f}") for f in
          ["elements.parquet", "embeddings.npy", "embeddings.faiss",
           "relationships.parquet", "manifest.json"]]
   ops += [CommitOperationAdd("README.md", "dist/rop_v2026.12/README.md"),
           CommitOperationDelete("v2026.04/"), CommitOperationDelete("v2026.08/")]
   HfApi().create_commit("DataTecnica/RoP_biomedical", ops, repo_type="dataset",
                         commit_message="Release v2026.12")
   ```
4. Tag that commit:
   ```bash
   hf repo tag create DataTecnica/RoP_biomedical v2026.12 --repo-type dataset -m "RoP release v2026.12"
   ```
5. Check that the dataset viewer shows the new release (the converter rebuilds
   `refs/convert/parquet` within minutes).
6. Cite the tag and its commit hash in the release notes and the paper.

## Downloading

### Latest release, pinned
```python
from huggingface_hub import hf_hub_download

path = hf_hub_download("DataTecnica/RoP_biomedical", "elements.parquet",
                       repo_type="dataset", revision="v2026.12")
```

```python
from datasets import load_dataset

ds = load_dataset("DataTecnica/RoP_biomedical", revision="v2026.12")
```

```bash
hf download DataTecnica/RoP_biomedical --repo-type dataset --revision v2026.12 --local-dir ./rop
wget https://huggingface.co/datasets/DataTecnica/RoP_biomedical/resolve/v2026.12/elements.parquet
```

Without `revision`, downloads come from `main`, which moves to each new
release. Pin a tag for reproducible work.

### Older releases
Inside their tags, v2026.04 and v2026.08 keep their folder paths:
```python
hf_hub_download("DataTecnica/RoP_biomedical", "v2026.08/elements.parquet",
                repo_type="dataset", revision="v2026.08")
```

## Build from source

```bash
git clone https://github.com/datatecnica/RoP_biomedical.git
cd RoP_biomedical
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[ingest]"

# CPU stages (download, raw, normalize, dedup, merge, relationships, validate, profile): ~12 min
python scripts/build_release.py --version 2026.12
# GPU stages (embedding, FAISS index, package): ~16 min on an A100
python scripts/build_release_gpu.py --version 2026.12 --run-dir runs/v2026.12/<run_id> \
  --log-dir logs/v2026.12/<run_id> --vectors-dir <dir> --out <bundle dir> --search-text two_view
```

Athena vocabularies must be downloaded by each user from athena.ohdsi.org and
placed in `data/sources/`. The GPU stage runs on a Kubernetes pod in our
setup; see `docs/SETUP.md` and `deploy/k8s/release_gpu.yaml`.

## Integrity check

```bash
cd rop   # the downloaded release
sha256sum -c <(jq -r '.files | to_entries[] | "\(.value.sha256)  \(.key)"' manifest.json)
```

## Citation

```bibtex
@dataset{rop,
  author    = {Vitale, Dan and Marini, Pietro and Nalls, Michael A.},
  title     = {RoP - Biomedical Reference of Parameters},
  year      = {2026},
  publisher = {Hugging Face},
  doi       = {10.57967/hf/8781},
  url       = {https://huggingface.co/datasets/DataTecnica/RoP_biomedical}
}
```

The author list is not settled: the manifest lists the three authors above,
while the attribution text below names five (decision D2 in
`docs/PROJECT_PLAN.md`).

## License

- **Code:** AGPLv3
- **Data** (anchors, elements, embeddings): CC-BY-NC-4.0; commercial use:
  info@datatecnica.com

Attribution (CC-BY-NC-4.0):
> This work includes data from RoP (Biomedical Reference of Parameters),
> © 2026 Pietro Marini, Alan Long, Hirotaka Iwaki, Mike Nalls, Dan Vitale (DataTecnica),
> licensed under CC-BY-NC-4.0. https://doi.org/10.57967/hf/8781

## Security screening

Before every push:
```bash
python3 scripts/security_screen.py
```
It checks file sizes, credentials and tokens, PHI/PII patterns, and that no
forbidden directory is tracked.
