#!/usr/bin/env python3
"""Topic view of the RoP embedding space (a supplementary figure, separate from Figure 3).

RoP has no topic field shared by all sources, so elements get keyword topics
(cognition, motor, sleep, imaging…) from item + description. The labels do not
depend on any model, so they are identical for every embedding run. This script
does not change Figure 3: it only reads the UMAP sample that Figure 3's `umap`
step wrote.

Subcommands:

    topics  Label the UMAP sample and measure, in the full embedding space,
            how often an element's k nearest neighbours from OTHER sources
            share its topic, against the topic's share among those sources
            (chance).
    grid    One UMAP per run coloured by topic, side by side, plus the
            same-topic share per topic and run.

Outputs are grouped by partitioning method, then by embedding run:
output/topics/<partition>/<run>/. Only `keywords` exists so far.

    python scripts/figure_topics.py topics --data-dir D \
        --umap output/figure3/sample15k_<run>/a_umap.parquet --out output/topics/keywords/<run>
    python scripts/figure_topics.py grid --results output/topics/keywords/<run> ... \
        --out output/topics/keywords
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from figure3_embedding_summary import _open_npy, _paths, _write_run, load_elements, logger

# RoP has no topic field shared by all sources, so topics come from keywords in
# item + description. The labels do not depend on any model, so they are the
# same for every run. First match wins (about 4% of labelled rows match more
# than one topic). Precise but incomplete: most rows get no topic.
TOPICS = {
    "Neuropathology": r"neuropatholog\w*|braak|cerad|thal phase|amyloid|\btau\b|tauopath\w*|lewy"
                      r"|neuritic|plaques?|tangles?|autops\w*|post-?mortem",
    "Cognition": r"\bmmse\b|\bmoca\b|cognit\w*|\bmemory\b|dementia|executive function"
                 r"|\bdelayed recall\b|word recall|neuropsycholog\w*",
    "Motor": r"updrs|tremor|\bgait\b|rigidity|bradykinesi\w*|dyskinesi\w*"
             r"|\bmotor (?:exam|function|score|symptom)\w*|muscle strength|range of motion|\bwalking\b"
             r"|(?:hip|knee|elbow|ankle|wrist|shoulder)\W{0,3}(?:\w+\W{1,3}){0,2}(?:flexion|extension|dorsiflexion)"
             r"|(?:flexion|extension|dorsiflexion)\W{0,3}(?:\w+\W{1,3}){0,2}(?:hip|knee|elbow|ankle|wrist|shoulder)",
    "Mood & behaviour": r"depress\w*|anxiety|anxious|\bmood\b|hallucinat\w*|psychos[ie]s|apathy|suicid\w*|agitation",
    "Sleep": r"\bsleep\b|\bsleeping\b|sleepiness|insomnia|polysomnogra\w*|\brem sleep\b|\bnap\b",
    "Substance use": r"smok\w*|tobacco|cigarette\w*|alcohol\w*|cannabis|marijuana|substance use",
    "Demographics": r"\bage at\b|date of birth|\bsex\b|gender|\brace\b|ethnicit\w*|education|marital"
                    r"|occupation|\bincome\b",
    "Imaging": r"\bmri\b|magnetic resonance|\bpet\b|\bct\b|computed tomograph\w*|imaging|x-?ray|ultrasound|\bscan\b",
    "Genetics": r"genotyp\w*|\bapoe\b|allele\w*|\bsnps?\b|polymorphism|sequencing|exome|genome",
    "Vital signs": r"blood pressure|heart rate|pulse rate|vital signs?|body weight"
                   r"|weight of (?:the )?(?:subject|participant|patient)|body height|\bheight\b"
                   r"|body mass index|\bbmi\b|body temperature|respiratory rate",
    "Medication": r"medication\w*|\bdose\b|dosage|prescri\w*|levodopa|oral tablet|capsule",
}
TOPIC_COLORS = ["#E69F00", "#0072B2", "#009E73", "#CC79A7", "#56B4E9", "#D55E00",
                "#882255", "#999933", "#44AA99", "#332288", "#AA4499"]


def topic_labels(items, descriptions) -> list[str | None]:
    import re

    rx = [(t, re.compile(p, re.IGNORECASE)) for t, p in TOPICS.items()]
    out = []
    for i, d in zip(items, descriptions):
        text = f"{i if isinstance(i, str) else ''} . {d if isinstance(d, str) else ''}"
        out.append(next((t for t, r in rx if r.search(text)), None))
    return out


def cmd_topics(args: argparse.Namespace) -> None:
    """Label the UMAP sample with keyword topics and measure, in the full
    embedding space, how often an element's nearest neighbours from OTHER
    sources share its topic (vs the topic's share among those sources)."""
    import numpy as np
    import pandas as pd

    paths = _paths(Path(args.data_dir))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    a = pd.read_parquet(args.umap)
    df = load_elements(paths["elements"]).set_index("row_idx")
    a["topic"] = topic_labels(df.loc[a.row_idx, "item"], df.loc[a.row_idx, "description"])
    a.to_parquet(out / "topics.parquet", index=False)

    X = _open_npy(paths["npy"])
    V = np.ascontiguousarray(X[np.sort(a.row_idx.to_numpy())], dtype="float32")
    a = a.sort_values("row_idx").reset_index(drop=True)
    src = a["authority"].to_numpy()
    top = a["topic"].to_numpy(dtype=object)
    q = np.flatnonzero(pd.notna(top))
    share = np.empty(len(q))
    t0 = time.time()
    for s in range(0, len(q), args.chunk):
        qi = q[s:s + args.chunk]
        S = V[qi] @ V.T
        S[src[qi][:, None] == src[None, :]] = -np.inf      # other sources only (excludes self)
        nn = np.argpartition(-S, args.k, axis=1)[:, :args.k]
        share[s:s + len(qi)] = (top[nn] == top[qi][:, None]).mean(1)
    logger.info("Neighbour topics for %d labelled rows in %.0fs", len(q), time.time() - t0)

    rows = []
    for t in TOPICS:
        m = top[q] == t
        if not m.any():
            continue
        # chance: share of topic t among the other-source rows each query can reach
        chance = np.mean([((top == t) & (src != s_)).sum() / (src != s_).sum() for s_ in src[q][m]])
        rows.append({"topic": t, "n": int(m.sum()), "n_sources": int(pd.Series(src[q][m]).nunique()),
                     "same_topic_share": float(share[m].mean()), "chance": float(chance)})
    res = pd.DataFrame(rows)
    res["lift"] = res["same_topic_share"] / res["chance"]
    res.to_csv(out / "topics.csv", index=False)
    overall = {"labelled": len(q), "sample": len(a), "k": args.k,
               "same_topic_share_micro": float(share.mean()),
               "same_topic_share_macro": float(res["same_topic_share"].mean())}
    logger.info("Same-topic share among %d other-source neighbours: %.3f (macro %.3f)",
                args.k, overall["same_topic_share_micro"], overall["same_topic_share_macro"])
    _write_run(out, "topics", vars(args), overall)


def cmd_topics_grid(args: argparse.Namespace) -> None:
    """One UMAP per run coloured by keyword topic, plus the same-topic share."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import pandas as pd

    runs = [Path(r) for r in args.results]
    labels = args.labels or [r.name for r in runs]
    n = len(runs)
    fig = plt.figure(figsize=(3.2 * n, 6.6))
    gs = fig.add_gridspec(2, n, height_ratios=[1, 0.85], hspace=0.35, wspace=0.08)
    colors = dict(zip(TOPICS, TOPIC_COLORS))
    tables = []
    for j, (r, lab) in enumerate(zip(runs, labels)):
        a = pd.read_parquet(r / "topics.parquet")
        ax = fig.add_subplot(gs[0, j])
        g = a[a.topic.isna()]
        ax.scatter(g.x, g.y, s=0.2, c="#DDDDDD", linewidths=0, rasterized=True)
        for t in TOPICS:
            g = a[a.topic == t]
            ax.scatter(g.x, g.y, s=0.8, c=colors[t], linewidths=0, rasterized=True, label=t)
        ax.set_title(lab, fontsize=8)
        ax.set_xticks([]), ax.set_yticks([])
        for sp in ax.spines.values():
            sp.set_visible(False)
        tables.append(pd.read_csv(r / "topics.csv").assign(run=lab))
    t = pd.concat(tables)
    ax = fig.add_subplot(gs[1, :])
    piv = t.pivot(index="topic", columns="run", values="same_topic_share").reindex(list(TOPICS))[labels]
    width = 0.8 / n
    for j, lab in enumerate(labels):
        ax.bar([i + (j - (n - 1) / 2) * width for i in range(len(piv))], piv[lab], width,
               label=lab, color=plt.get_cmap("Greys")(0.3 + 0.6 * j / max(n - 1, 1)))
    chance = t.groupby("topic")["chance"].mean().reindex(list(TOPICS))
    ax.scatter(range(len(piv)), chance, marker="_", s=120, c="#D55E00", zorder=3, label="chance")
    ax.set_xticks(range(len(piv)))
    ax.set_xticklabels(piv.index, rotation=30, ha="right", fontsize=7)
    ax.set_ylabel(f"Share of {args.k} nearest other-source\nneighbours with the same topic", fontsize=7)
    ax.set_ylim(0, 1)
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(fontsize=6, frameon=False, ncol=n + 1, loc="upper right")
    handles = [plt.Line2D([], [], ls="", marker="o", ms=4, color=colors[k], label=k) for k in TOPICS]
    fig.legend(handles=handles, loc="upper center", ncol=6, fontsize=6, frameon=False,
               bbox_to_anchor=(0.5, 1.0))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for ext in ("png", "pdf"):
        fig.savefig(out / f"topics_grid.{ext}", dpi=300, bbox_inches="tight")
    piv.assign(chance=chance).to_csv(out / "topics_grid.csv")
    logger.info("Wrote topics_grid.png/.pdf/.csv to %s", out)


def main(argv: list[str] | None = None) -> None:
    import logging

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s %(message)s")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("topics", help="keyword topics on a UMAP sample; same-topic neighbour share")
    s.add_argument("--data-dir", required=True, help="folder with elements.parquet and embeddings.npy")
    s.add_argument("--umap", required=True, help="a_umap.parquet from Figure 3's umap step (read only)")
    s.add_argument("--out", required=True)
    s.add_argument("--k", type=int, default=10)
    s.add_argument("--chunk", type=int, default=2048)
    s.set_defaults(func=cmd_topics)

    s = sub.add_parser("grid", help="UMAPs coloured by topic for several runs, side by side")
    s.add_argument("--results", nargs="+", required=True, help="output dirs of `topics`")
    s.add_argument("--labels", nargs="+")
    s.add_argument("--k", type=int, default=10, help="only for the axis label")
    s.add_argument("--out", required=True)
    s.set_defaults(func=cmd_topics_grid)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
