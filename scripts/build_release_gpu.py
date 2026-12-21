#!/usr/bin/env python3
"""GPU stages of a RoP release build: embed + index, then package.

Runs on the GPU machine after scripts/build_release.py has written
elements.parquet. Logs use the same format as the local stages (millisecond
timestamps, file:line) and go to <log-dir>/build_gpu.log, with summary.json
and findings.jsonl beside it.

  embed    default (--search-text two_view): scripts/embed_two_view.py (V8),
           active rows indexed, deprecated rows embedded but not indexed.
           With --search-text clean: figure3_embedding_summary.py reembed (V1),
           clean search_text (rop.embed.clean_search_text), SapBERT, mean pooling,
           512 tokens, L2-normalised; IVF4096,Flat inner-product index, cells
           trained on GPU. It indexes every row, so it refuses elements.parquet
           with deprecated rows
  package  scripts/package_release.py: copies, checksums, manifest

Usage:
    python scripts/build_release_gpu.py --version 2026.12 --run-dir /work/v2026.12/run2 \\
        --log-dir /work/v2026.12/logs/run2 --vectors-dir /work/v2026.12/run2/vectors \\
        --out /work/v2026.12/rop_v2026.12 [--stages embed,package]
"""
from __future__ import annotations

import argparse
import logging
import runpy
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from rop import runlog  # noqa: E402
from rop.runlog import stage  # noqa: E402

log = logging.getLogger("build_release_gpu")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", required=True)
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    ap.add_argument("--vectors-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--stages", default="embed,package")
    ap.add_argument("--batch", type=int, default=512)
    ap.add_argument("--search-text", choices=["clean", "two_view"], default="two_view",
                    help="clean: one text per element (V1); two_view: name+synonyms and description "
                         "encoded separately and averaged (V8, scripts/embed_two_view.py)")
    a = ap.parse_args()
    gpu_log = a.log_dir / "gpu"
    runlog.setup(gpu_log)
    stages = [s.strip() for s in a.stages.split(",")]
    import torch
    log.info("torch %s, cuda %s, device %s", torch.__version__, torch.cuda.is_available(),
             torch.cuda.get_device_name(0) if torch.cuda.is_available() else "-")

    if "embed" in stages and a.search_text == "two_view":
        with stage("embed") as rec:
            runlog.run_logged([sys.executable, str(REPO / "scripts/embed_two_view.py"),
                               "--elements", str(a.run_dir / "elements.parquet"), "--out", str(a.vectors_dir),
                               "--device", "cuda", "--index-device", "cuda", "--batch", str(a.batch),
                               "--log-every", "50000"], "embed_two_view", cwd=REPO)
            rec["vectors_dir"] = str(a.vectors_dir)
            rec["search_text"] = "two_view"
    elif "embed" in stages:
        import duckdb
        el = a.run_dir / "elements.parquet"
        if "is_active" in [r[0] for r in duckdb.connect().execute(
                f"DESCRIBE SELECT * FROM read_parquet('{el}')").fetchall()]:
            # The clean path (figure3_embedding_summary.py) indexes every row; deprecated rows must stay out.
            raise SystemExit("elements.parquet has deprecated rows: use --search-text two_view, "
                             "which keeps them out of the index")
        with stage("embed") as rec:
            argv = ["figure3_embedding_summary.py", "reembed",
                    "--elements", str(a.run_dir / "elements.parquet"), "--out", str(a.vectors_dir),
                    "--model", "sapbert", "--template", "clean", "--device", "cuda",
                    "--batch", str(a.batch), "--log-every", "50000", "--index-device", "cuda"]
            log.info("running %s", " ".join(argv))
            sys.argv = argv
            # Root logging is already configured, so the script's basicConfig is a no-op
            # and its lines carry the run format.
            try:
                runpy.run_path(str(REPO / "scripts/figure3_embedding_summary.py"), run_name="__main__")
            except SystemExit as exc:  # the script ends with sys.exit(main())
                if exc.code not in (None, 0):
                    raise RuntimeError(f"reembed exited with code {exc.code}") from exc
            rec["vectors_dir"] = str(a.vectors_dir)

    if "package" in stages:
        with stage("package") as rec:
            runlog.run_logged([sys.executable, str(REPO / "scripts/package_release.py"),
                               "--version", a.version, "--run-dir", str(a.run_dir),
                               "--log-dir", str(a.log_dir), "--vectors-dir", str(a.vectors_dir),
                               "--out", str(a.out), "--link"], "package_release", cwd=REPO)
            rec["out"] = str(a.out)
    log.info("done")


if __name__ == "__main__":
    main()
