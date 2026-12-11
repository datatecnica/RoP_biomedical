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
    themes  Partition by the curated anchors: assign every element of a run to
            its nearest anchor (data/anchors, 224 anchors in 13 themes),
            encoded with the run's own model.
    themes-grid  One UMAP per run coloured by theme, plus each source's share
            per theme.
    cluster Data-driven partition of a run's sample: `dpmm` (PCA, then a
            Dirichlet-process Gaussian mixture) or `umap-hdbscan`, refitted
            over seeds and settings to measure stability.
    cluster-grid  Maps coloured by cluster for several partitions.
    phrases Per cluster: the phrases nearest its centroid in the embedding
            space, plus central and random members, as input for naming.
    cluster-map  One partition on the 2D map, labelled with names.csv.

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
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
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


# =============================================================================
# anchors: curated themes as the partition (output/topics/anchors/<run>/)
# =============================================================================

# data/anchors/NN_*.json: 224 expert-curated anchor elements in 13 themes
# (5b is a sub-theme of 5; 13a and 13b are kept apart as in the README).
THEMES = {"01": "1 Identity", "02": "2 Time", "03": "3 Sex", "04": "4 Ancestry & pedigree",
          "05": "5 Biosample", "05b": "5 Biosample", "06": "6 Omics", "07": "7 Imaging",
          "08": "8 Clinical instruments", "09": "9 Governance", "10": "10 Data assets",
          "11": "11 Summary statistics", "12": "12 Clinical concepts",
          "13a": "13a Resources", "13b": "13b Collections"}
THEME_ORDER = list(dict.fromkeys(THEMES.values()))
THEME_COLORS = ["#7F7F7F", "#17BECF", "#E377C2", "#BCBD22", "#2CA02C", "#9467BD", "#1F77B4",
                "#D62728", "#8C564B", "#AEC7E8", "#FF7F0E", "#C7C7C7", "#FFBB78", "#98DF8A"]
ANCHOR_MODELS = {"sapbert": "cambridgeltl/SapBERT-from-PubMedBERT-fulltext",
                 "biolord": "FremyCompany/BioLORD-2023"}


def load_anchors(anchor_dir: Path):
    import json

    import pandas as pd

    rows = []
    for f in sorted(anchor_dir.glob("*.json")):
        theme = THEMES[f.stem.split("_")[0]]
        rows += [{"theme": theme, "anchor": a["item"], "description": a["description"]}
                 for a in json.loads(f.read_text())]
    return pd.DataFrame(rows)


def cmd_themes(args: argparse.Namespace) -> None:
    """Assign every element to its nearest anchor, and so to a curated theme.

    Anchors are encoded from their description with the run's own model, so
    the assignment shows how that embedding space is organised around the
    themes. Every run uses the same anchor text."""
    import json

    import numpy as np
    import pandas as pd

    from rop.embed import EmbeddingConfig, encode_texts

    paths = _paths(Path(args.data_dir))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    anchors = load_anchors(Path(args.anchors))
    A = encode_texts(anchors["description"].tolist(),
                     EmbeddingConfig(model_name=ANCHOR_MODELS[args.model], device=args.device))
    A = np.ascontiguousarray(A, dtype="float32")
    theme_id = anchors["theme"].map(THEME_ORDER.index).to_numpy()

    X = _open_npy(paths["npy"])
    n = X.shape[0]
    best = np.empty(n, dtype="int16")
    cos = np.empty(n, dtype="float32")
    margin = np.empty(n, dtype="float32")       # best cosine minus best cosine of any other theme
    t0 = time.time()
    for s in range(0, n, args.chunk):
        S = np.asarray(X[s:s + args.chunk]) @ A.T
        b = S.argmax(1)
        r = np.arange(len(b))
        best[s:s + len(b)], cos[s:s + len(b)] = b, S[r, b]
        S[theme_id[None, :] == theme_id[b][:, None]] = -np.inf
        margin[s:s + len(b)] = cos[s:s + len(b)] - S.max(1)
    logger.info("Assigned %d elements to %d anchors in %.0fs", n, len(anchors), time.time() - t0)

    df = load_elements(paths["elements"])
    df["theme"] = anchors["theme"].to_numpy()[best]
    df["anchor"] = anchors["anchor"].to_numpy()[best]
    df["cosine"], df["margin"] = cos, margin
    src = df["authority"].where(~df["is_project"], "Project collections")
    pd.crosstab(src, df["theme"]).reindex(columns=THEME_ORDER, fill_value=0).to_csv(out / "theme_by_source.csv")
    g = df.groupby("theme")
    summ = pd.DataFrame({"n": g.size(), "median_cosine": g["cosine"].median(),
                         "median_margin": g["margin"].median(),
                         "n_sources": g["authority"].nunique()}).reindex(THEME_ORDER).fillna(0)
    summ.insert(0, "n_anchors", anchors["theme"].value_counts().reindex(THEME_ORDER))
    summ.to_csv(out / "theme_summary.csv")
    top = (df.groupby(["theme", "anchor"]).size().rename("n").reset_index()
             .sort_values("n", ascending=False).head(40))
    top.to_csv(out / "top_anchors.csv", index=False)
    a = pd.read_parquet(args.umap).merge(df[["row_idx", "theme", "anchor", "cosine", "margin"]], on="row_idx")
    a.to_parquet(out / "themes.parquet", index=False)
    (out / "themes.json").write_text(json.dumps(
        {"settings": {k: str(v) for k, v in vars(args).items() if k != "func"},
         "elements": int(n), "anchors": len(anchors), "anchor_text": "description",
         "median_cosine": float(np.median(cos)), "median_margin": float(np.median(margin))}, indent=2))
    logger.info("Wrote %s (median cosine to nearest anchor %.3f)", out, float(np.median(cos)))


def cmd_themes_grid(args: argparse.Namespace) -> None:
    """One UMAP per run coloured by theme; below it, each source's share per theme."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import pandas as pd

    runs = [Path(r) for r in args.results]
    labels = args.labels or [r.name for r in runs]
    n = len(runs)
    colors = dict(zip(THEME_ORDER, THEME_COLORS))
    fig = plt.figure(figsize=(3.4 * n, 7.4))
    gs = fig.add_gridspec(2, n, height_ratios=[1, 0.95], hspace=0.18, wspace=0.08)
    rows = []
    for j, (r, lab) in enumerate(zip(runs, labels)):
        a = pd.read_parquet(r / "themes.parquet")
        ax = fig.add_subplot(gs[0, j])
        for t in a["theme"].value_counts().index:        # largest first, small themes on top
            g = a[a.theme == t]
            ax.scatter(g.x, g.y, s=0.5, c=colors[t], linewidths=0, rasterized=True)
        ax.set_title(lab, fontsize=8)
        ax.set_xticks([]), ax.set_yticks([])
        for sp in ax.spines.values():
            sp.set_visible(False)
        c = pd.read_csv(r / "theme_by_source.csv", index_col=0)
        share = c.div(c.sum(1), axis=0)
        ax = fig.add_subplot(gs[1, j])
        ax.imshow(share.to_numpy(), cmap="Greys", vmin=0, vmax=1, aspect="auto")
        ax.set_xticks(range(share.shape[1]))
        ax.set_xticklabels([t.split(" ")[0] for t in share.columns], fontsize=6)
        ax.set_yticks(range(share.shape[0]))
        ax.set_yticklabels(share.index if j == 0 else [], fontsize=6)
        ax.set_xlabel("Theme", fontsize=7)
        rows.append(share.assign(run=lab))
    handles = [plt.Line2D([], [], ls="", marker="o", ms=4, color=colors[t], label=t) for t in THEME_ORDER]
    fig.legend(handles=handles, loc="upper center", ncol=7, fontsize=6, frameon=False,
               bbox_to_anchor=(0.5, 1.0))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for ext in ("png", "pdf"):
        fig.savefig(out / f"themes_grid.{ext}", dpi=300, bbox_inches="tight")
    pd.concat(rows).to_csv(out / "themes_grid.csv")
    logger.info("Wrote themes_grid.png/.pdf/.csv to %s", out)


# =============================================================================
# cluster: data-driven partitions (output/topics/<method>/<run>/)
# =============================================================================
#   dpmm          PCA, then a variational Dirichlet-process Gaussian mixture
#                 (diagonal covariances, truncated at --max-components)
#   umap-hdbscan  UMAP to 10 dimensions (min_dist 0), then HDBSCAN
#   umap10d-dpmm  the same mixture with full covariances on the 10D UMAP used by
#                 umap-hdbscan (same seeds, so the two differ only in the clusterer)
#   umap2d-dpmm   the same mixture with full covariances on the 2D map of Figure 3a
#                 (UMAP distorts densities: clusters describe the map, not the embedding)
# Each method is refitted over seeds x one setting (alpha / min_cluster_size);
# the adjusted Rand index against the reference fit measures stability.

def _element_text(df):
    it, de = df["item"].fillna(""), df["description"].fillna("")
    return (it.where(it == de, it + ". " + de)).str.strip(". ").str.slice(0, 300)


def _fit_dpmm(Z, alpha, seed, k, max_iter, covariance="diag"):
    from sklearn.mixture import BayesianGaussianMixture

    m = BayesianGaussianMixture(n_components=k, covariance_type=covariance,
                                weight_concentration_prior_type="dirichlet_process",
                                weight_concentration_prior=alpha, init_params="kmeans",
                                max_iter=max_iter, tol=1e-3, random_state=seed).fit(Z)
    P = m.predict_proba(Z)
    return P.argmax(1), P.max(1), {"converged": bool(m.converged_), "n_iter": int(m.n_iter_)}


def _fit_umap(V, seed):
    import umap

    return umap.UMAP(n_components=10, n_neighbors=30, min_dist=0.0, metric="cosine",
                     random_state=seed).fit_transform(V)


def _fit_hdbscan(U, mcs):
    from sklearn.cluster import HDBSCAN

    h = HDBSCAN(min_cluster_size=mcs, min_samples=10).fit(U)
    return h.labels_, h.probabilities_, {}


def cmd_cluster(args: argparse.Namespace) -> None:
    import json

    import numpy as np
    import pandas as pd
    from joblib import Parallel, delayed
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics import adjusted_mutual_info_score, adjusted_rand_score

    paths = _paths(Path(args.data_dir))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    a = pd.read_parquet(args.umap).sort_values("row_idx").reset_index(drop=True)
    seeds = list(range(args.seeds))
    t0 = time.time()
    if args.method != "umap2d-dpmm":                   # the 2D method only needs the saved map
        V = np.ascontiguousarray(_open_npy(paths["npy"])[a.row_idx.to_numpy()], dtype="float32")

    if args.method in ("dpmm", "umap2d-dpmm"):
        if args.method == "dpmm":
            from sklearn.decomposition import PCA

            pca = PCA(n_components=args.pca_dims, random_state=0).fit(V)
            Z, cov = pca.transform(V), "diag"
            logger.info("PCA to %d dims keeps %.1f%% of the variance", args.pca_dims,
                        100 * pca.explained_variance_ratio_.sum())
        else:
            Z, cov = a[["x", "y"]].to_numpy(dtype="float64"), "full"
        default = 1.0 / args.max_components
        grid = [(al, sd) for al in (default, 1.0, 100.0) for sd in seeds]
        fits = Parallel(n_jobs=args.jobs)(
            delayed(_fit_dpmm)(Z, al, sd, args.max_components, args.max_iter, cov) for al, sd in grid)
        names = [{"alpha": al, "seed": sd} for al, sd in grid]
        space = Z
    elif args.method == "umap10d-dpmm":
        U = Parallel(n_jobs=min(args.jobs, len(seeds)))(delayed(_fit_umap)(V, sd) for sd in seeds)
        np.save(out / "umap10d.npy", U[0].astype("float32"))
        default = 1.0 / args.max_components
        grid = [(al, sd) for al in (default, 1.0, 100.0) for sd in seeds]
        fits = Parallel(n_jobs=args.jobs)(
            delayed(_fit_dpmm)(U[sd].astype("float64"), al, sd, args.max_components, args.max_iter, "full")
            for al, sd in grid)
        names = [{"alpha": al, "seed": sd} for al, sd in grid]
        space = U[0]
    else:
        U = Parallel(n_jobs=min(args.jobs, len(seeds)))(delayed(_fit_umap)(V, sd) for sd in seeds)
        grid = [(mcs, sd) for mcs in (100, 50, 200) for sd in seeds]
        fits = Parallel(n_jobs=args.jobs)(delayed(_fit_hdbscan)(U[sd], mcs) for mcs, sd in grid)
        names = [{"min_cluster_size": mcs, "seed": sd} for mcs, sd in grid]
        space = U[0]
    logger.info("%d fits of %s in %.0fs", len(fits), args.method, time.time() - t0)

    ref = fits[0][0]                                   # first setting, seed 0
    rows = []
    for nm, (lab, _, info) in zip(names, fits):
        both = (lab >= 0) & (ref >= 0)
        sizes = np.bincount(lab[lab >= 0])
        rows.append({**nm, **info, "clusters": int((sizes > 0).sum()),
                     "clusters_100plus": int((sizes >= 100).sum()),
                     "noise_share": float((lab < 0).mean()),
                     "ari_vs_reference": float(adjusted_rand_score(ref[both], lab[both]))})
    pd.DataFrame(rows).to_csv(out / "stability.csv", index=False)

    lab, prob, _ = fits[0]
    order = pd.Series(lab[lab >= 0]).value_counts().index       # relabel by size, noise stays -1
    remap = {old: new for new, old in enumerate(order)}
    a["cluster"] = [remap.get(x, -1) for x in lab]
    a["probability"] = prob
    a.to_parquet(out / "clusters.parquet", index=False)

    df = load_elements(paths["elements"]).set_index("row_idx").loc[a.row_idx]
    text = _element_text(df).to_numpy()
    src = a["authority"].where(~a["is_project"], "Project collections").to_numpy()
    cl = a["cluster"].to_numpy()
    K = int(cl.max()) + 1
    tfidf = TfidfVectorizer(stop_words="english", token_pattern=r"(?u)\b[a-zA-Z][a-zA-Z-]{2,}\b",
                            max_features=30000, sublinear_tf=True)
    M = tfidf.fit_transform([" ".join(text[cl == k]) for k in range(K)])
    vocab = np.array(tfidf.get_feature_names_out())
    rows = []
    for k in range(K):
        idx = np.flatnonzero(cl == k)
        c = space[idx].mean(0)
        near = idx[np.argsort(((space[idx] - c) ** 2).sum(1))[:8]]
        vc = pd.Series(src[idx]).value_counts()
        rows.append({"cluster": k, "n": len(idx), "n_sources": len(vc), "top_source": vc.index[0],
                     "top_source_share": float(vc.iloc[0] / len(idx)),
                     "terms": ", ".join(vocab[np.asarray(M[k].todense()).ravel().argsort()[::-1][:10]]),
                     "examples": " || ".join(t[:110] for t in text[near])})
    cs = pd.DataFrame(rows)
    cs.to_csv(out / "clusters.csv", index=False)

    kw = np.array(topic_labels(df["item"], df["description"]), dtype=object)
    ok = (cl >= 0)
    lk = ok & pd.notna(kw)
    st = pd.read_csv(out / "stability.csv")
    summary = {"method": args.method, "run": out.name, "sample": len(a), "clusters": K,
               "clusters_100plus": int((cs.n >= 100).sum()), "noise_share": float((cl < 0).mean()),
               "median_cluster_size": float(cs.n.median()),
               "single_source_clusters": int((cs.top_source_share >= 0.95).sum()),
               "elements_in_single_source_clusters": float(cs.loc[cs.top_source_share >= 0.95, "n"].sum() / ok.sum()),
               "median_sources_per_cluster": float(cs.n_sources.median()),
               "ami_with_source": float(adjusted_mutual_info_score(src[ok], cl[ok])),
               "ami_with_keyword_topics": float(adjusted_mutual_info_score(kw[lk].astype(str), cl[lk])),
               "ari_same_setting_other_seeds": st.iloc[1:len(seeds)]["ari_vs_reference"].round(3).tolist(),
               "ari_other_settings": st.iloc[len(seeds):]["ari_vs_reference"].round(3).tolist(),
               "settings": {k: str(v) for k, v in vars(args).items() if k != "func"}}
    (out / "clusters.json").write_text(json.dumps(summary, indent=2))
    logger.info("%s: %d clusters (%d with 100+), noise %.1f%%, ARI across seeds %s", args.method, K,
                summary["clusters_100plus"], 100 * summary["noise_share"], summary["ari_same_setting_other_seeds"])


def cmd_cluster_grid(args: argparse.Namespace) -> None:
    """Maps coloured by cluster for several partitions, with size and source-mix distributions."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    import pandas as pd
    from sklearn.metrics import adjusted_mutual_info_score, adjusted_rand_score

    runs = [Path(r) for r in args.results]
    labels = args.labels or [f"{r.parent.name} / {r.name}" for r in runs]
    n = len(runs)
    fig = plt.figure(figsize=(4.2 * n, 7.6))
    gs = fig.add_gridspec(2, n, height_ratios=[1, 0.6], hspace=0.2, wspace=0.25)
    pal = np.array([plt.get_cmap("tab20")(i) for i in range(20)])
    rng = np.random.default_rng(0)
    parts = []
    for j, (r, lab) in enumerate(zip(runs, labels)):
        a = pd.read_parquet(r / "clusters.parquet").sort_values("row_idx")
        cs = pd.read_csv(r / "clusters.csv")
        parts.append(a["cluster"].to_numpy())
        col = pal[rng.permutation(int(a.cluster.max()) + 1) % 20]
        ax = fig.add_subplot(gs[0, j])
        g = a[a.cluster < 0]
        ax.scatter(g.x, g.y, s=0.2, c="#DDDDDD", linewidths=0, rasterized=True)
        g = a[a.cluster >= 0]
        ax.scatter(g.x, g.y, s=0.5, c=col[g.cluster.to_numpy()], linewidths=0, rasterized=True)
        ax.set_title(f"{lab}\n{len(cs)} clusters, {100 * (a.cluster < 0).mean():.0f}% unassigned", fontsize=8)
        ax.set_xticks([]), ax.set_yticks([])
        for sp in ax.spines.values():
            sp.set_visible(False)
        ax = fig.add_subplot(gs[1, j])
        ax.scatter(cs.n, cs.top_source_share, s=6, c="#1F4E79", alpha=0.6, linewidths=0)
        ax.set_xscale("log")
        ax.set_ylim(0, 1.03)
        ax.set_xlabel("Cluster size (elements in the sample)", fontsize=7)
        ax.set_ylabel("Share of the largest source", fontsize=7)
        ax.tick_params(labelsize=6)
        ax.spines[["top", "right"]].set_visible(False)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for ext in ("png", "pdf"):
        fig.savefig(out / f"cluster_grid.{ext}", dpi=300, bbox_inches="tight")
    rows = []
    for i in range(n):
        for j in range(i + 1, n):
            ok = (parts[i] >= 0) & (parts[j] >= 0)
            rows.append({"a": labels[i], "b": labels[j], "n_both_assigned": int(ok.sum()),
                         "ari": adjusted_rand_score(parts[i][ok], parts[j][ok]),
                         "ami": adjusted_mutual_info_score(parts[i][ok], parts[j][ok])})
    pd.DataFrame(rows).to_csv(out / "cluster_agreement.csv", index=False)
    logger.info("Wrote cluster_grid.png/.pdf and cluster_agreement.csv to %s", out)


def cmd_phrases(args: argparse.Namespace) -> None:
    """Describe each cluster of a partition for naming.

    The centroid is the normalised mean of the members' vectors in the full
    embedding space. Candidate phrases (1-3 words, taken from the members'
    own text) are encoded with the run's model and ranked by cosine to the
    centroid, with a diversity penalty (maximal marginal relevance)."""
    import numpy as np
    import pandas as pd
    from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, CountVectorizer

    from rop.embed import EmbeddingConfig, encode_texts

    paths = _paths(Path(args.data_dir))
    cdir = Path(args.clusters)
    a = pd.read_parquet(cdir / "clusters.parquet").sort_values("row_idx").reset_index(drop=True)
    cs = pd.read_csv(cdir / "clusters.csv").set_index("cluster")
    V = np.ascontiguousarray(_open_npy(paths["npy"])[a.row_idx.to_numpy()], dtype="float32")
    df = load_elements(paths["elements"]).set_index("row_idx").loc[a.row_idx]
    text = _element_text(df).to_numpy()
    src = a["authority"].where(~a["is_project"], "Project collections").to_numpy()
    cl = a["cluster"].to_numpy()
    K = int(cl.max()) + 1
    rng = np.random.default_rng(0)

    cands, cents = [], np.zeros((K, V.shape[1]), dtype="float32")
    for k in range(K):
        idx = np.flatnonzero(cl == k)
        c = V[idx].mean(0)
        cents[k] = c / np.linalg.norm(c)
        cv = CountVectorizer(ngram_range=(1, 3), binary=True, min_df=min(3, len(idx)),
                             token_pattern=r"(?u)\b[a-zA-Z][a-zA-Z0-9-]+\b")
        try:
            df_k = np.asarray(cv.fit_transform(text[idx]).sum(0)).ravel()
        except ValueError:
            cands.append([])
            continue
        keep = []
        for j in df_k.argsort()[::-1]:
            w = cv.get_feature_names_out()[j].split()
            if w[0] in ENGLISH_STOP_WORDS or w[-1] in ENGLISH_STOP_WORDS or len(w[0]) < 3:
                continue
            keep.append(" ".join(w))
            if len(keep) == args.candidates:
                break
        cands.append(keep)
    vocab = sorted({c for ks in cands for c in ks})
    logger.info("Encoding %d candidate phrases for %d clusters", len(vocab), K)
    E = np.asarray(encode_texts(vocab, EmbeddingConfig(model_name=ANCHOR_MODELS[args.model], device=args.device)),
                   dtype="float32")
    pos = {c: i for i, c in enumerate(vocab)}

    rows = []
    for k in range(K):
        idx = np.flatnonzero(cl == k)
        P = E[[pos[c] for c in cands[k]]] if cands[k] else np.zeros((0, E.shape[1]), "float32")
        sim = P @ cents[k]
        chosen = []
        while len(chosen) < min(args.k, len(sim)):               # maximal marginal relevance
            pen = (P @ P[chosen].T).max(1) if chosen else np.zeros(len(sim))
            score = 0.7 * sim - 0.3 * pen
            score[chosen] = -np.inf
            chosen.append(int(score.argmax()))
        central = idx[np.argsort(-(V[idx] @ cents[k]))[:args.central]]
        vc = pd.Series(src[idx]).value_counts()
        per = max(1, args.members // len(vc))                    # random members, spread across sources
        rand = np.concatenate([rng.choice(idx[src[idx] == s_], min(per, int(n_)), replace=False)
                               for s_, n_ in vc.items()])[:args.members]
        rows.append({"cluster": k, "n": len(idx),
                     "sources": "; ".join(f"{s_} {100 * n_ / len(idx):.0f}%" for s_, n_ in vc.head(5).items()),
                     "cohesion": float((V[idx] @ cents[k]).mean()),
                     "centroid_phrases": "; ".join(f"{cands[k][i]} ({sim[i]:.2f})" for i in chosen),
                     "tfidf_terms": cs.loc[k, "terms"],
                     "central_members": " || ".join(t[:140] for t in text[central]),
                     "random_members": " || ".join(t[:140] for t in text[rand])})
    pd.DataFrame(rows).to_csv(cdir / "phrases.csv", index=False)
    np.save(cdir / "centroids.npy", cents)
    logger.info("Wrote phrases.csv and centroids.npy to %s", cdir)


def cmd_cluster_map(args: argparse.Namespace) -> None:
    """One partition on the 2D map, with the names of its largest clusters (names.csv)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    import pandas as pd

    cdir = Path(args.clusters)
    a = pd.read_parquet(cdir / "clusters.parquet")
    names = pd.read_csv(cdir / "names.csv").set_index("cluster")
    pal = np.array([plt.get_cmap("tab20")(i) for i in range(20)])
    col = pal[np.random.default_rng(0).permutation(int(a.cluster.max()) + 1) % 20]
    fig, ax = plt.subplots(figsize=(11, 10))
    g = a[a.cluster < 0]
    ax.scatter(g.x, g.y, s=0.3, c="#DDDDDD", linewidths=0, rasterized=True)
    g = a[a.cluster >= 0]
    ax.scatter(g.x, g.y, s=0.8, c=col[g.cluster.to_numpy()], linewidths=0, rasterized=True)
    lo, hi = a[["x", "y"]].quantile(0.005), a[["x", "y"]].quantile(0.995)
    ax.set_xlim(lo.x, hi.x), ax.set_ylim(lo.y, hi.y)
    med = g.groupby("cluster")[["x", "y"]].median()
    for k in names.sort_values("n", ascending=False).index[:args.top]:
        ax.text(med.x[k], med.y[k], names.name[k], fontsize=4.5, ha="center", va="center",
                bbox={"boxstyle": "round,pad=0.15", "fc": "white", "ec": "none", "alpha": 0.75})
    ax.set_xticks([]), ax.set_yticks([])
    for sp in ax.spines.values():
        sp.set_visible(False)
    for ext in ("png", "pdf"):
        fig.savefig(cdir / f"cluster_map.{ext}", dpi=300, bbox_inches="tight")
    logger.info("Wrote cluster_map.png/.pdf to %s", cdir)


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

    s = sub.add_parser("themes", help="assign every element to its nearest curated anchor/theme")
    s.add_argument("--data-dir", required=True, help="folder with elements.parquet and embeddings.npy")
    s.add_argument("--umap", required=True, help="a_umap.parquet from Figure 3's umap step (read only)")
    s.add_argument("--out", required=True)
    s.add_argument("--model", required=True, choices=sorted(ANCHOR_MODELS), help="the model of this run")
    s.add_argument("--anchors", default=str(Path(__file__).resolve().parent.parent / "data" / "anchors"))
    s.add_argument("--device", default=None)
    s.add_argument("--chunk", type=int, default=100_000)
    s.set_defaults(func=cmd_themes)

    s = sub.add_parser("themes-grid", help="UMAPs coloured by theme for several runs, side by side")
    s.add_argument("--results", nargs="+", required=True, help="output dirs of `themes`")
    s.add_argument("--labels", nargs="+")
    s.add_argument("--out", required=True)
    s.set_defaults(func=cmd_themes_grid)

    s = sub.add_parser("cluster", help="data-driven partition of a run's sample, with a stability check")
    s.add_argument("--method", required=True, choices=["dpmm", "umap-hdbscan", "umap2d-dpmm", "umap10d-dpmm"])
    s.add_argument("--data-dir", required=True, help="folder with elements.parquet and embeddings.npy")
    s.add_argument("--umap", required=True, help="a_umap.parquet from Figure 3's umap step (read only)")
    s.add_argument("--out", required=True, help="output/topics/<method>/<run>")
    s.add_argument("--seeds", type=int, default=3)
    s.add_argument("--jobs", type=int, default=3)
    s.add_argument("--pca-dims", type=int, default=96)
    s.add_argument("--max-components", type=int, default=300)
    s.add_argument("--max-iter", type=int, default=300)
    s.set_defaults(func=cmd_cluster)

    s = sub.add_parser("cluster-grid", help="maps coloured by cluster for several partitions")
    s.add_argument("--results", nargs="+", required=True, help="output dirs of `cluster`")
    s.add_argument("--labels", nargs="+")
    s.add_argument("--out", required=True)
    s.set_defaults(func=cmd_cluster_grid)

    s = sub.add_parser("phrases", help="centroid-nearest phrases and member samples per cluster, for naming")
    s.add_argument("--clusters", required=True, help="output dir of `cluster`")
    s.add_argument("--data-dir", required=True)
    s.add_argument("--model", required=True, choices=sorted(ANCHOR_MODELS), help="the model of this run")
    s.add_argument("--device", default=None)
    s.add_argument("--k", type=int, default=12, help="phrases kept per cluster")
    s.add_argument("--candidates", type=int, default=200)
    s.add_argument("--central", type=int, default=8)
    s.add_argument("--members", type=int, default=20)
    s.set_defaults(func=cmd_phrases)

    s = sub.add_parser("cluster-map", help="one partition on the 2D map with its cluster names")
    s.add_argument("--clusters", required=True, help="output dir of `cluster`, holding names.csv")
    s.add_argument("--top", type=int, default=60, help="label this many of the largest clusters")
    s.set_defaults(func=cmd_cluster_map)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
