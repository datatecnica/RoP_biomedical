#!/usr/bin/env python3
"""Package a RoP release: elements.parquet, embeddings.npy, embeddings.faiss
and manifest.json with SHA-256 checksums, in the v2026.08 manifest format.

Statistics are computed from the files, not typed in. The manifest also gets
a "build" block: code commit, input checksums (inputs.json from the build
run), search_text recipe and the decisions that shaped this release.

Usage:
    python scripts/package_release.py --version 2026.12 --run-dir runs/v2026.12/run1 \\
        --vectors-dir /work/data/v2026.12 --out dist/rop_v2026.12 [--link]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from rop import runlog  # noqa: E402
from rop.runlog import finding, stage  # noqa: E402

log = logging.getLogger("package_release")
PROJECT = ("DataTecnica-boutique", "AMP (SysBio FAIRplex)")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 22):
            h.update(chunk)
    return h.hexdigest()


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", required=True)
    ap.add_argument("--run-dir", type=Path, required=True, help="build run data (inputs.json)")
    ap.add_argument("--log-dir", type=Path, required=True, help="build run logs (summary.json); package log goes here too")
    ap.add_argument("--vectors-dir", type=Path, required=True,
                    help="reembed output: elements.parquet, embeddings.npy, embeddings.faiss, reembed.json")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--link", action="store_true", help="hard-link large files instead of copying")
    a = ap.parse_args()
    runlog.setup(a.log_dir / f"package_{datetime.now():%Y%m%d-%H%M%S}")

    import duckdb
    import numpy as np

    with stage("package") as rec:
        a.out.mkdir(parents=True, exist_ok=True)
        files = {}
        for name in ("elements.parquet", "embeddings.npy", "embeddings.faiss", "relationships.parquet"):
            src = (a.run_dir if name == "relationships.parquet" else a.vectors_dir) / name
            dst = a.out / name
            if name == "relationships.parquet" and not src.exists():
                log.warning("no relationships.parquet in %s; bundle without it", a.run_dir)
                continue
            if not src.exists():
                raise FileNotFoundError(src)
            if dst.exists():
                dst.unlink()
            if a.link:
                os.link(src.resolve(), dst)  # a hard link to the file, never to a symlink
            else:
                shutil.copy2(src, dst)
            files[name] = {"size_bytes": dst.stat().st_size, "size_human": human(dst.stat().st_size),
                           "sha256": sha256(dst)}
            log.info("%s: %s sha256 %s", name, files[name]["size_human"], files[name]["sha256"])

        con = duckdb.connect()
        el = a.out / "elements.parquet"
        q = lambda s: con.execute(s.replace("{EL}", f"read_parquet('{el}')")).fetchall()
        n = q("SELECT count(*) FROM {EL}")[0][0]
        cols = [r[0] for r in q("DESCRIBE SELECT * FROM {EL}")]
        # Counts by source and collection describe the active elements; deprecated rows are counted apart.
        act = "is_active" if "is_active" in cols else "true"
        n_active = q(f"SELECT count(*) FROM {{EL}} WHERE {act}")[0][0]
        by = dict(q(f"SELECT source_authority, count(*) FROM {{EL}} WHERE {act} GROUP BY 1"))
        colls = sorted(c for c, in q(f"SELECT DISTINCT unnest(member_of_collections) FROM {{EL}} WHERE {act}"))
        boutique = by.get("DataTecnica-boutique", 0)
        amp = by.get("AMP (SysBio FAIRplex)", 0)
        amp_colls = sorted(c for c, in q(f"SELECT DISTINCT unnest(member_of_collections) FROM {{EL}} "
                                         f"WHERE {act} AND source_authority = 'AMP (SysBio FAIRplex)'"))
        emb = np.load(a.out / "embeddings.npy", mmap_mode="r")
        if emb.shape[0] != n:
            finding("package", "alignment", "error", f"embeddings rows {emb.shape[0]} != elements {n}")
            raise RuntimeError("row mismatch between elements and embeddings")
        norms = np.linalg.norm(np.asarray(emb[:: max(1, n // 20000)], dtype=np.float32), axis=1)
        log.info("embedding norms on a sample: min %.6f max %.6f", norms.min(), norms.max())
        if abs(norms.min() - 1) > 1e-3 or abs(norms.max() - 1) > 1e-3:
            finding("package", "norms", "error", "embeddings not L2-normalised",
                    min=float(norms.min()), max=float(norms.max()))
        import faiss
        index = faiss.read_index(str(a.out / "embeddings.faiss"))
        # Deprecated rows are embedded but not indexed (ids = row numbers of active rows).
        if index.ntotal != n_active:
            finding("package", "index", "error", f"index holds {index.ntotal} vectors, active elements {n_active}")
            raise RuntimeError("index size mismatch")
        dep_by = dict(q("SELECT source_authority, count(*) FROM {EL} WHERE NOT is_active GROUP BY 1")) \
            if "is_active" in cols else {}
        reembed = json.loads((a.vectors_dir / "reembed.json").read_text()) \
            if (a.vectors_dir / "reembed.json").exists() else {}
        summary = json.loads((a.log_dir / "summary.json").read_text())
        inputs = json.loads((a.run_dir / "inputs.json").read_text())

        manifest = {
            "version": f"v{a.version}",
            "created": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "description": (f"RoP v{a.version} - {n_active / 1e6:.2f}M active biomedical CDEs with SapBERT embeddings "
                            f"+ {len([c for c in colls if c not in amp_colls])} project collections "
                            f"+ AMP (SysBio FAIRplex) collection"
                            + (f"; plus {n - n_active:,} deprecated elements kept for reference" if n > n_active else "")),
            "status": "DRAFT, private: not for redistribution",
            "authors": ["Dan Vitale", "Pietro Marini", "Michael A. Nalls"],
            "organization": "DataTecnica",
            "license": "AGPLv3 (code) + CC-BY-NC-4.0 (data)",
            "total_size_bytes": sum(f["size_bytes"] for f in files.values()),
            "total_size_human": human(sum(f["size_bytes"] for f in files.values())),
            "statistics": {
                "total_cdes": n,
                "active_cdes": n_active,
                "deprecated_cdes": n - n_active,
                "deprecated_by_source_authority": dict(sorted(dep_by.items(), key=lambda kv: -kv[1])),
                "counts_note": "foundation/boutique/amp counts, by_source_authority and collections "
                               "count active elements only",
                "foundation_cdes": n_active - boutique - amp,
                "boutique_cdes": boutique,
                "amp_cdes": amp,
                "by_source_authority": dict(sorted(by.items(), key=lambda kv: -kv[1])),
                "boutique_collections": len([c for c in colls if c not in amp_colls]),
                "amp_collections": len(amp_colls),
                "collections": colls,
                "embedding_model": reembed.get("model", "cambridgeltl/SapBERT-from-PubMedBERT-fulltext"),
                "embedding_dim": int(emb.shape[1]),
                "faiss_index_type": "IVF4096,Flat",
                "faiss_indexed_rows": "active elements only; ids are row numbers of elements.parquet",
                "faiss_metric": "INNER_PRODUCT",
            },
            "sources": ["OMOP/Athena", "HPO", "Mondo", "NINDS-CDE", "CDISC", "PhenX", "BIDS",
                        "DICOM", "DUO", "Boutique Collections", "AMP (SysBio FAIRplex)"],
            "files": files,
            "build": {
                "code_commit": summary.get("code_commit"),
                "code_dirty": summary.get("code_dirty"),
                "run_id": summary.get("run_id"),
                "search_text": reembed.get("search_text") or
                               ("clean: name; up to 3 synonyms (none for project rows); "
                                "description. No source names or codes (rop.embed.clean_search_text)"),
                "encoding": "mean pooling, 512-token truncation, L2-normalised, float32",
                "athena_nonstandard_vocabularies_kept": ["NAACCR"],
                "amp": "carried over unchanged from v2026.08 (input file not available)",
                "inputs": inputs.get("sources"),
                "pydicom_version": inputs.get("pydicom_version"),
                "reembed": {k: reembed.get(k) for k in ("versions", "encode_seconds", "index_seconds")},
            },
        }
        if (a.run_dir / "staging_collections" / "carry_duo.flag").exists():
            manifest["build"]["duo"] = "carried over unchanged from v2026.08 (current DUO could not be parsed)"
        if "relationships.parquet" in files:
            manifest["build"]["relationships"] = (
                "relationships.parquet: relationships between RoP elements as each source published "
                "them (relationship name, direction and annotations verbatim); both ends are rop_ids")
        (a.out / "manifest.json").write_text(json.dumps(manifest, indent=2))
        rec.update(rows=n, files={k: v["sha256"] for k, v in files.items()})
        log.info("manifest written: %s", a.out / "manifest.json")


if __name__ == "__main__":
    main()
