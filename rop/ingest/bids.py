"""BIDS specification controlled vocabulary ingest.

The Brain Imaging Data Structure (BIDS) defines entities, suffixes, and
metadata fields used to organize neuroimaging datasets. The spec is
distributed as a git repo under CC0 from
github.com/bids-standard/bids-specification.

For RoP, BIDS contributes Theme 7 (Imaging Acquisition) controlled vocabulary
entries — the entity names (sub-, ses-, task-, run-) and metadata field
keys (RepetitionTime, EchoTime, FlipAngle) that BIDS pipelines expect.

Download instructions:
    git clone --depth 1 https://github.com/bids-standard/bids-specification.git \\
        data/sources/bids
"""
from __future__ import annotations

import logging
import time
from datetime import date
from pathlib import Path
from typing import Iterator

from rop.ingest._common import (
    DEFAULT_SOURCES_DIR,
    IngestStats,
    git_clone,
)
from rop.schema import RoPElement

logger = logging.getLogger(__name__)

from rop.normalize.bids import normalize_object  # noqa: E402

from rop.runlog import note_skip  # noqa: E402

BIDS_REPO_URL = "https://github.com/bids-standard/bids-specification.git"


def find_bids_schema_dir(sources_dir: Path = DEFAULT_SOURCES_DIR) -> Path:
    """The BIDS schema lives in src/schema/ as YAML files since BIDS 1.7+."""
    bids_dir = Path(sources_dir) / "bids"
    schema_dir = bids_dir / "src" / "schema"
    if schema_dir.is_dir():
        return schema_dir
    # Older layouts
    candidates = list(bids_dir.rglob("schema")) + list(bids_dir.rglob("schema.json"))
    if candidates:
        return candidates[0] if candidates[0].is_dir() else candidates[0].parent
    raise FileNotFoundError(
        f"BIDS schema not found in {bids_dir}. Run: git clone --depth 1 "
        f"{BIDS_REPO_URL} {bids_dir}"
    )


def download_bids(sources_dir: Path = DEFAULT_SOURCES_DIR):
    return git_clone(BIDS_REPO_URL, Path(sources_dir) / "bids")


def ingest_bids(
    schema_dir: Path | None = None,
    *,
    source_version: str | None = None,
    retrieved_date: date | None = None,
    sources_dir: Path = DEFAULT_SOURCES_DIR,
) -> Iterator[RoPElement]:
    """Yield RoPElement per BIDS entity, suffix, datatype, and metadata field.

    BIDS schema is YAML under src/schema/objects/ with subfolders:
        entities.yaml          — sub, ses, task, run, ...
        suffixes.yaml          — T1w, T2w, bold, dwi, ...
        datatypes.yaml         — anat, func, dwi, ...
        metadata.yaml          — RepetitionTime, EchoTime, ...
    """
    try:
        import yaml
    except ImportError:
        logger.warning("PyYAML not installed; skipping BIDS ingest. "
                       "Run: pip install pyyaml")
        return

    schema_dir = schema_dir or find_bids_schema_dir(sources_dir)
    retrieved_date = retrieved_date or date.today()
    source_version = source_version or f"BIDS-{retrieved_date.isoformat()}"

    objects_dir = Path(schema_dir) / "objects"
    if not objects_dir.is_dir():
        # Fall back to recursive search
        yaml_files = list(Path(schema_dir).rglob("*.yaml"))
    else:
        yaml_files = list(objects_dir.rglob("*.yaml"))

    for yaml_path in yaml_files:
        try:
            with yaml_path.open(encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
        except Exception as exc:
            logger.warning("Skipped BIDS YAML %s: %s", yaml_path, exc)
            note_skip("BIDS", "validation_error", yaml_path)
            continue

        if not isinstance(data, dict):
            note_skip("BIDS", "yaml_not_mapping", yaml_path)
            continue

        # Categorize file by parent folder
        category = yaml_path.parent.name  # "entities", "suffixes", etc.

        for key, defn in data.items():
            el = normalize_object(key, defn, category, source_version=source_version,
                                  retrieved_date=retrieved_date)
            if el is not None:
                yield el


def run_ingest(sources_dir: Path = DEFAULT_SOURCES_DIR) -> IngestStats:
    stats = IngestStats(source_name="BIDS")
    t0 = time.time()
    for _ in ingest_bids(sources_dir=sources_dir):
        stats.rows_yielded += 1
    stats.elapsed_seconds = time.time() - t0
    return stats
