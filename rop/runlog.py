"""Run logging for release builds: one verbose log file per run, stage timing,
row-skip counters and data-quality findings.

Every build writes to runs/<version>/<run_id>/:
    build.log      DEBUG and above, from every module and every subprocess
    findings.jsonl one JSON object per data-quality finding
    summary.json   per-stage status, timing, row counts and skip counts

The console shows INFO and above. Parsers call note_skip() when they drop a
row, so a release can say how many rows each source lost and why.
"""
from __future__ import annotations

import json
import logging
import subprocess
import sys
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Any

logger = logging.getLogger("rop.runlog")

#: (source, reason) -> rows skipped. Filled by parsers through note_skip().
SKIP_COUNTS: Counter = Counter()
#: How many examples of each (source, reason) go to the log at DEBUG.
SKIP_EXAMPLES = 5

_run_dir: Path | None = None
_summary: dict[str, Any] = {"stages": []}


def note_skip(source: str, reason: str, detail: Any = None) -> None:
    """Count a dropped row; log the first few examples of each reason."""
    key = (source, reason)
    SKIP_COUNTS[key] += 1
    if SKIP_COUNTS[key] <= SKIP_EXAMPLES:
        logger.debug("skip %s [%s] %s", source, reason, str(detail)[:200] if detail is not None else "")


#: (where, event) -> count of notable transformations that change data but drop nothing.
EVENT_COUNTS: Counter = Counter()


def note_event(where: str, event: str, detail: Any = None) -> None:
    """Count a notable transformation; log the first few examples at DEBUG."""
    key = (where, event)
    EVENT_COUNTS[key] += 1
    if EVENT_COUNTS[key] <= SKIP_EXAMPLES:
        logger.debug("event %s [%s] %s", where, event, str(detail)[:200] if detail is not None else "")


def skips_for(source: str) -> dict[str, int]:
    return {r: n for (s, r), n in SKIP_COUNTS.items() if s == source}


def setup(run_dir: Path, console_level: int = logging.INFO) -> Path:
    """Send DEBUG+ from every logger to run_dir/build.log, INFO+ to the console."""
    global _run_dir
    run_dir.mkdir(parents=True, exist_ok=True)
    _run_dir = run_dir
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    root.setLevel(logging.DEBUG)
    # Time to the millisecond, the file and line that logged, the logger name.
    # Lines from a subprocess show runlog.py and logger "sub.<script>".
    fmt = logging.Formatter(
        "%(asctime)s.%(msecs)03d %(levelname)-7s %(filename)s:%(lineno)d [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    fh = logging.FileHandler(run_dir / "build.log", encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    ch = logging.StreamHandler(sys.stderr)
    ch.setLevel(console_level)
    ch.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(ch)
    # Third-party chatter stays out of the debug log.
    for noisy in ("urllib3", "filelock", "fsspec", "huggingface_hub", "matplotlib", "numba",
                  "httpcore", "httpcore2", "httpx", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.captureWarnings(True)
    # A resumed run keeps the stages already recorded.
    prev = run_dir / "summary.json"
    if prev.exists():
        try:
            _summary.update(json.loads(prev.read_text()))
            logger.info("Resuming run: %d stages already in summary.json", len(_summary.get("stages", [])))
        except json.JSONDecodeError:
            logger.warning("summary.json unreadable; starting a new one")
    logger.info("Run directory: %s", run_dir)
    return run_dir / "build.log"


def finding(stage: str, check: str, level: str, message: str, **data: Any) -> None:
    """Record a data-quality finding (level: info, warn or error)."""
    rec = {"stage": stage, "check": check, "level": level, "message": message, **data}
    log = {"info": logger.info, "warn": logger.warning, "error": logger.error}[level]
    log("FINDING %s/%s: %s %s", stage, check, message,
        json.dumps(data, default=str)[:500] if data else "")
    if _run_dir is not None:
        with (_run_dir / "findings.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")


@contextmanager
def stage(name: str, **info: Any):
    """Time a stage, log start/end, and record its outcome in summary.json.

    Yields a dict the stage can fill (row counts, outputs). An exception is
    logged with its traceback, recorded as failed, and re-raised.
    """
    rec: dict[str, Any] = {"stage": name, **info}
    logger.info("=" * 20 + " STAGE %s: start " + "=" * 20, name)
    t0 = time.time()
    try:
        yield rec
        rec["status"] = "ok"
    except BaseException as exc:
        rec["status"] = "failed"
        rec["error"] = f"{type(exc).__name__}: {exc}"
        logger.exception("STAGE %s failed", name)
        raise
    finally:
        rec["seconds"] = round(time.time() - t0, 1)
        logger.info("=" * 20 + " STAGE %s: %s in %.1fs " + "=" * 20,
                    name, rec.get("status", "?"), rec["seconds"])
        _summary["stages"] = [s for s in _summary["stages"] if s["stage"] != name] + [rec]
        write_summary()


def write_summary(**extra: Any) -> None:
    _summary.update(extra)
    if _run_dir is not None:
        (_run_dir / "summary.json").write_text(json.dumps(_summary, indent=2, default=str))


def run_logged(cmd: list[str], name: str, cwd: Path | None = None, env: dict | None = None) -> None:
    """Run a subprocess; every output line goes to the log (stdout INFO, stderr WARNING)."""
    log = logging.getLogger(f"sub.{name}")
    log.info("$ %s", " ".join(map(str, cmd)))
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, bufsize=1)
    assert p.stdout is not None
    for line in p.stdout:
        line = line.rstrip()
        if line:
            log.info("%s", line)
    rc = p.wait()
    if rc != 0:
        raise RuntimeError(f"{name} exited with code {rc}")
