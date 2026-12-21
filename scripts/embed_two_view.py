#!/usr/bin/env python3
"""Embed a release with the two-view search text (V8 of the search-text ablation).

Each element is encoded twice with SapBERT: once as "name; up to 3 synonyms"
and once as its description (when it says something else), and the two
L2-normalised vectors are averaged and renormalised (rop.embed.two_view_texts,
rop.embed.encode_two_view). Project rows get no synonyms: AMP's
alternate_names hold the names of the OMOP concepts they were mapped to.

Writes the same data directory as `figure3_embedding_summary.py reembed`
(elements.parquet link, embeddings.npy, embeddings.faiss, reembed.json), so
scripts/package_release.py runs on it unchanged.

Usage:
    python scripts/embed_two_view.py --elements runs/v2026.12/run7/elements.parquet \\
        --out /work/v2026.12/run7/vectors_v8 --device cuda --index-device cuda
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

log = logging.getLogger("embed_two_view")

MODEL = "cambridgeltl/SapBERT-from-PubMedBERT-fulltext"
PROJECT_AUTHORITIES = ("DataTecnica-boutique", "AMP (SysBio FAIRplex)")
SEARCH_TEXT = ("two-view: 'name; up to 3 synonyms' (none for project rows) and the description "
               "encoded separately, averaged and renormalised (rop.embed.encode_two_view). "
               "No source names or codes")


def _versions() -> dict[str, str]:
    import importlib
    out = {"python": sys.version.split()[0]}
    for m in ("numpy", "faiss", "duckdb", "torch", "transformers", "sentence_transformers"):
        try:
            out[m] = getattr(importlib.import_module(m), "__version__", "?")
        except ImportError:
            continue
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--elements", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--index-device", default="cpu", help="where the IVF cells are trained (cpu or a torch device)")
    ap.add_argument("--batch", type=int, default=512)
    ap.add_argument("--log-every", type=int, default=50000)
    ap.add_argument("--limit", type=int, default=None, help="first N rows only (test)")
    ap.add_argument("--seed", type=int, default=1234)
    a = ap.parse_args()
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    import duckdb
    import numpy as np

    from rop.embed import EmbeddingConfig, encode_two_view, train_ivf_centroids, two_view_texts

    src = a.elements.resolve()
    out = a.out
    out.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(":memory:")
    has_active = "is_active" in [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{src}')").fetchall()]
    rows = con.execute(
        f"SELECT item, description, alternate_names, source_authority, "
        f"{'is_active' if has_active else 'true'} FROM read_parquet('{src}', "
        "file_row_number=true) ORDER BY file_row_number" + (f" LIMIT {a.limit}" if a.limit else "")).fetchall()
    # Deprecated rows (is_active false) get a vector, row-aligned as every row, but stay out of the index.
    active_ids = np.array([i for i, r in enumerate(rows) if r[4] is not False], dtype="int64")
    log.info("%s active rows go into the index; %s deprecated rows are embedded only",
             f"{len(active_ids):,}", f"{len(rows) - len(active_ids):,}")
    first, second = [], []
    for item, desc, alt, auth, _ in rows:
        f, s = two_view_texts(item, desc, None if auth in PROJECT_AUTHORITIES else alt)
        first.append(f)
        second.append(s)
    log.info("%s elements; %s with a separate description vector", f"{len(rows):,}",
             f"{sum(bool(s) for s in second):,}")
    for i in range(0, len(rows), max(1, len(rows) // 5))[:5]:
        log.info("[%s] %r + %r", rows[i][3], first[i][:100], second[i][:100])

    cfg = EmbeddingConfig(model_name=MODEL, batch_size=a.batch, device=a.device)
    t0 = time.time()
    vecs = encode_two_view(first, second, cfg, log_every=a.log_every)
    enc_s = time.time() - t0
    npy = out / "embeddings.npy"
    np.save(npy, vecs)
    log.info("encoded in %.0fs; wrote %s %s", enc_s, npy, vecs.shape)

    t0 = time.time()
    lists = 4096 if len(active_ids) >= 39 * 4096 else max(1, len(active_ids) // 39)
    cent = out / "ivf_centroids.npy"
    ids_npy = out / "index_row_ids.npy"
    np.save(ids_npy, active_ids)
    if a.index_device == "cpu":
        cent.unlink(missing_ok=True)
    else:
        np.save(cent, train_ivf_centroids(vecs[active_ids], lists, device=a.index_device, seed=a.seed))
    del vecs
    log.info("building IVF%d index (cells trained on %s)", lists, a.index_device)
    # own process: FAISS and torch must not share one (OpenMP runtimes clash on macOS)
    subprocess.run([sys.executable, "-c",
                    ("import sys, os, numpy as np, faiss; sys.path.insert(0, sys.argv[1]);"
                     "from rop.embed import build_faiss_index;"
                     "v = np.load(sys.argv[2]); c = np.load(sys.argv[5]) if os.path.exists(sys.argv[5]) else None;"
                     "ids = np.load(sys.argv[6]);"
                     "faiss.write_index(build_faiss_index(v, use_ivf=True, ivf_lists=int(sys.argv[3]),"
                     " centroids=c, ids=ids), sys.argv[4])"),
                    str(REPO), str(npy), str(lists), str(out / "embeddings.faiss"), str(cent), str(ids_npy)],
                   check=True)
    idx_s = time.time() - t0

    link = out / "elements.parquet"
    if a.limit:
        duckdb.sql(f"COPY (SELECT * EXCLUDE (file_row_number) FROM read_parquet('{src}', file_row_number=true) "
                   f"WHERE file_row_number < {a.limit} ORDER BY file_row_number) TO '{link}' (FORMAT parquet)")
    else:
        # Always point at this run's input: a link left by an earlier run into the same --out
        # would pair these vectors with another table.
        if link.is_symlink() or link.exists():
            link.unlink()
        os.symlink(src, link)
    (out / "reembed.json").write_text(json.dumps({
        "step": "embed_two_view", "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "settings": {k: str(v) for k, v in vars(a).items()}, "versions": _versions(),
        "model": MODEL, "search_text": SEARCH_TEXT, "rows": len(first), "indexed_rows": int(len(active_ids)),
        "encode_seconds": round(enc_s, 1), "index": f"IVF{lists},Flat inner product",
        "index_cells_trained_on": a.index_device, "index_seconds": round(idx_s, 1)}, indent=2))
    log.info("wrote %s (encode %.0fs, index %.0fs)", out, enc_s, idx_s)


if __name__ == "__main__":
    main()
