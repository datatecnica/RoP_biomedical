"""HP <-> UMLS mappings (Monarch Initiative), the mapping set HPO points to for UMLS.

hp.obo no longer carries UMLS cross-references; HPO's docs/developers/mappings.md
lists HP-UMLS as a separate SSSOM mapping set, derived by Monarch from MedGen's
MedGenIDMappings.txt. The file is kept as published in the raw layer
(rop/raw.py, source "hp_umls"). It holds identifiers only (UMLS CUIs), no UMLS
content. Its SSSOM licence field is "unspecified", so it is not part of the
release bundle; UMLS is not a RoP vocabulary, so its rows never become RoP
relationships (both ends must be RoP elements) and are counted as unresolved.
"""
from __future__ import annotations

from pathlib import Path

from rop.ingest._common import DEFAULT_SOURCES_DIR, DownloadResult, http_download

HP_UMLS_URL = "https://data.monarchinitiative.org/mappings/latest/umls_hp.sssom.tsv"
FILE_NAME = "umls_hp.sssom.tsv"


def download_hp_umls(sources_dir: Path = DEFAULT_SOURCES_DIR) -> DownloadResult:
    """Fetch the mapping set once; later runs reuse the file (its SHA-256 is recorded)."""
    return http_download(HP_UMLS_URL, Path(sources_dir) / "hp_umls" / FILE_NAME)


def find_hp_umls_file(sources_dir: Path = DEFAULT_SOURCES_DIR) -> Path:
    p = Path(sources_dir) / "hp_umls" / FILE_NAME
    if not p.exists():
        raise FileNotFoundError(f"{p} not found. Download from {HP_UMLS_URL}")
    return p
