"""Which search_text recipe works best? Retrieval of known equivalents and topic mixing.

For each recipe, a corpus of release elements is encoded with SapBERT (the
release model) and scored two ways:

    recall    For elements with a known equivalent in another source
              authority, is the equivalent among the k nearest neighbours
              (exact cosine search over the corpus)? Equivalents come from
              codes the release already holds, never from the text:
                amp-omop     shared canonical_concept_id (AMP and OMOP)
                mondo-hpo    a Mondo element's HP: cross-reference
                umls         HPO and Mondo elements sharing a UMLS CUI
                ncit-cdisc   a Mondo/HPO NCIT cross-reference = a CDISC code
              Pairs are split by connected component into dev and test
              halves; choose on dev, report test.
    mixing    On the 96,253-element topic sample: UMAP 10D + variational DP
              mixture (as scripts/figure_topics.py, one seed), then how much
              the clusters follow source authority.

No recipe puts cross-reference codes in the text, so the recall test is not
circular. AMP's alternate_names are the names of the OMOP concepts AMP was
mapped to, so project rows never get synonyms (they would leak the answers).

    python scripts/search_text_ablation.py --elements /work/release/elements.parquet \
        --sample /work/topics/umap10d-dpmm/biolord-clean/clusters.parquet --out /work/ablation
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from rop.embed import _code_like, _tidy, clean_search_text  # noqa: E402

PROJECT = ("DataTecnica-boutique", "AMP (SysBio FAIRplex)")
MODEL = "cambridgeltl/SapBERT-from-PubMedBERT-fulltext"


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


# --------------------------------------------------------------------------- data

def load(elements: str) -> pd.DataFrame:
    import duckdb
    c = duckdb.connect()
    c.execute("SET enable_progress_bar = false")
    cols = {r[0] for r in c.execute(f"DESCRIBE SELECT * FROM read_parquet('{elements}')").fetchall()}
    # Deprecated rows (v2026.12+) are not in the search index: keep them out of the corpus.
    # row_idx stays the row number in elements.parquet.
    active = "WHERE coalesce(is_active, true)" if "is_active" in cols else ""
    return c.execute(f"""
        SELECT file_row_number AS row_idx, source_authority AS authority, source_code, item, description,
               alternate_names, item_type, unit_of_measure, "values" AS vals, canonical_concept_id,
               metadata_variants[1].omop_domain_id AS omop_domain,
               metadata_variants[1].omop_concept_class_id AS omop_class,
               member_of_collections[1] AS collection,
               list_concat(coalesce(metadata_variants[1].hpo_xrefs, []),
                           coalesce(metadata_variants[1].mondo_xrefs, [])) AS xrefs
        FROM read_parquet('{elements}', file_row_number = true) {active} ORDER BY file_row_number""").df()


def pairs(df: pd.DataFrame, hp_umls: str | None = None) -> pd.DataFrame:
    """Edges (a, b, set) between equivalent elements of different authorities.

    hp_umls: Monarch's HP<->UMLS SSSOM mappings (raw layer, mappings.parquet).
    HPO releases after v2026.08 no longer carry UMLS xrefs in hp.obo; with this
    file the HPO side of the umls set comes from the mapping set instead."""
    edges = []

    def rows_by_code(auth: str) -> dict[str, list[int]]:
        g = df[df.authority == auth]
        return g.groupby("source_code").row_idx.agg(list).to_dict()
    c = df.dropna(subset=["canonical_concept_id"])
    for _, g in c.groupby("canonical_concept_id"):
        if g.authority.nunique() > 1:
            r = g[["row_idx", "authority"]].to_numpy()
            edges += [(a, b, "amp-omop") for a, x in r for b, y in r if a < b and x != y]
    x = df[["row_idx", "authority", "xrefs"]].explode("xrefs").dropna(subset=["xrefs"])
    if hp_umls:
        m = pd.read_parquet(hp_umls, columns=["subject_id", "object_id"]).dropna()
        hp_rows = rows_by_code("HPO")
        m = m[m.object_id.isin(hp_rows)].assign(row_idx=lambda d: d.object_id.map(hp_rows)).explode("row_idx")
        extra = pd.DataFrame({"row_idx": m.row_idx.astype(int).to_numpy(), "authority": "HPO",
                              "xrefs": "UMLS:" + m.subject_id.str.split(":", n=1).str[1].to_numpy()})
        x = pd.concat([x[~((x.authority == "HPO") & x.xrefs.str.startswith("UMLS:"))], extra],
                      ignore_index=True)
    x[["pfx", "code"]] = x.xrefs.str.split(":", n=1, expand=True)
    hpo = rows_by_code("HPO")
    m = x[(x.authority == "Mondo") & (x.pfx == "HP")]
    edges += [(a, int(b), "mondo-hpo") for a, k in zip(m.row_idx, m.code) for b in hpo.get("HP:" + k, [])]
    u = x[x.pfx == "UMLS"]
    for _, g in u.groupby("code"):
        h, d = g[g.authority == "HPO"].row_idx, g[g.authority == "Mondo"].row_idx
        edges += [(a, b, "umls") for a in h for b in d]
    cd = rows_by_code("CDISC")
    n = x[x.pfx == "NCIT"]
    edges += [(a, int(b), "ncit-cdisc") for a, k in zip(n.row_idx, n.code) for b in cd.get(k, [])]
    e = pd.DataFrame(edges, columns=["a", "b", "set"]).drop_duplicates(["a", "b"])
    # dev/test split by connected component, so no equivalent sits on both sides
    parent: dict[int, int] = {}

    def find(i):
        while parent.setdefault(i, i) != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for a, b in zip(e.a, e.b):
        parent[find(a)] = find(b)
    comp = e.a.map(find)
    e["split"] = np.where(comp.map(lambda r: (r * 2654435761) % 1000 < 500), "dev", "test")
    return e


# ------------------------------------------------------------------------ recipes

def _s(v):
    return _tidy(v) if isinstance(v, str) and v.strip() else ""


def _syns(r, n):
    return None if r.authority in PROJECT else r.alternate_names if n else None


def _name_syn(r, n=3):
    name = _s(r.item)
    name = name if name and not _code_like(name) else ""
    out, seen = ([name] if name else []), {name.lower()}
    for s in (r.alternate_names if isinstance(r.alternate_names, str) and r.authority not in PROJECT else "").split("|"):
        s = _tidy(s)
        if s and not _code_like(s) and s.lower() not in seen and len(out) < n + 1:
            seen.add(s.lower())
            out.append(s)
    return "; ".join(out)


def _extra(r):
    bits = [b for b in (_s(r.item_type), _s(r.omop_domain), _s(r.omop_class)) if b]
    if _s(r.unit_of_measure):
        bits.append(f"unit {_s(r.unit_of_measure)}")
    return ", ".join(dict.fromkeys(bits))


def _vals(r, n=6):
    v = _s(r.vals)
    if not v:
        return ""
    parts = [p.strip() for p in re.split(r"[|;\n]", v) if p.strip()]
    return "values: " + ", ".join(parts[:n])


def _released(r):
    desc = _s(r.description) or _s(r.item)
    if r.authority in PROJECT:
        return desc
    src = f"{r.authority} {r.source_code}" if _s(r.source_code) else r.authority
    return " ".join([desc, src] + ([r.collection] if _s(r.collection) else []))


def _join(a, b):
    return f"{a.rstrip('.')}. {b}" if a and b else a or b


def _clean(r, n=3):
    return clean_search_text(r.item, r.description, _syns(r, n), max_synonyms=n)


RECIPES = {
    "V0_released": _released,
    "V1_clean": _clean,
    "V2_name_only": lambda r: _name_syn(r) or _s(r.description),
    "V3_all_synonyms": lambda r: _clean(r, 50),
    "V4_clean_type_domain": lambda r: _join(_clean(r), _extra(r)),
    "V5_clean_values": lambda r: _join(_clean(r), _vals(r)),
    "V6_clean_source": lambda r: f"{_clean(r)} [{'AMP' if r.authority.startswith('AMP') else r.authority}]",
    "V7_clean_code": lambda r: f"{_clean(r)} ({_s(r.source_code)})" if _s(r.source_code) else _clean(r),
    "V8_two_vectors": None,  # name+synonyms and description encoded separately, then averaged
    "V9_three_vectors": None,  # V8 plus a permissible-values vector ("answer options: ...")
    "V10_three_vectors_half": None,  # as V9 with the values vector at half weight
}
WEIGHTS = {"V8_two_vectors": 0.0, "V9_three_vectors": 1.0, "V10_three_vectors_half": 0.5}


def _answer_options(r, n=10):
    """"answer options: a, b, c" from the values column; numeric codes ("1 = Yes") stripped,
    repeats dropped (NINDS lists appear twice), at most n options."""
    v = _s(r.vals)
    if not v:
        return ""
    opts = []
    for part in re.split(r"[|;\n]", v):
        part = re.sub(r"^\s*-?\d+(\.\d+)?\s*[=:-]\s*", "", part).strip()
        if part and part.lower() not in {o.lower() for o in opts}:
            opts.append(part)
    return "answer options: " + ", ".join(opts[:n]) if opts else ""


# ---------------------------------------------------------------------- encoding

class Encoder:
    def __init__(self, device):
        from sentence_transformers import SentenceTransformer
        self.m = SentenceTransformer(MODEL, device=device)
        self.m.max_seq_length = 512

    def __call__(self, texts):
        t0 = time.time()
        v = self.m.encode([t or " " for t in texts], batch_size=256, convert_to_numpy=True,
                          normalize_embeddings=True, show_progress_bar=False)
        log(f"  encoded {len(texts):,} texts in {time.time() - t0:.0f}s")
        return v.astype("float32")


def vectors(name, rows, sub, enc):
    if name in WEIGHTS:
        names = [_name_syn(r) for r in sub.itertuples()]
        a = enc([n or _s(r.description) for n, r in zip(names, sub.itertuples())])
        has = np.array([bool(n) and bool(_s(r.description)) and _s(r.description).lower() != n.lower()
                        for n, r in zip(names, sub.itertuples())])
        b = enc([_s(r.description) if h else "" for r, h in zip(sub.itertuples(), has)])
        v = a + np.where(has[:, None], b, 0)
        w = WEIGHTS[name]
        if w:
            opts = [_answer_options(r) for r in sub.itertuples()]
            hv = np.array([bool(o) for o in opts])
            if hv.any():
                c = np.zeros_like(v)
                c[hv] = enc([o for o in opts if o])
                v = v + w * c
        return v / np.linalg.norm(v, axis=1, keepdims=True)
    return enc([RECIPES[name](r) for r in sub.itertuples()])


# ----------------------------------------------------------------------- scoring

def recall(V, rows, e, device, ks=(1, 10, 64)):
    """One row per query element with set 'all' (a hit is any of its equivalents), then one row
    per (query, set) it belongs to (a hit is an equivalent from that set). Splits are by
    connected component, so all of an element's pairs share its split."""
    import torch
    pos = pd.Series(np.arange(len(rows)), index=rows)
    tgt: dict[int, set] = {}
    by_set: dict[tuple[int, str], set] = {}
    split = {}
    for a, b, st, sp in e[["a", "b", "set", "split"]].itertuples(index=False):
        for x, y in ((a, b), (b, a)):
            tgt.setdefault(x, set()).add(y)
            by_set.setdefault((x, st), set()).add(y)
            split[x] = sp
    q = np.array(sorted(tgt))
    C = torch.from_numpy(V).to(device).half()
    top_of = {}
    for i in range(0, len(q), 1024):
        qi = q[i:i + 1024]
        S = torch.from_numpy(V[pos[qi].to_numpy()]).to(device).half() @ C.T
        S[torch.arange(len(qi)), torch.from_numpy(pos[qi].to_numpy()).to(device)] = -9  # drop self
        top = S.topk(max(ks), dim=1).indices.cpu().numpy()
        for j, a in enumerate(qi):
            top_of[a] = rows[top[j]]
    recs = [(a, split[a], "all", tgt[a]) for a in q]
    recs += [(a, split[a], st, t) for (a, st), t in sorted(by_set.items())]
    out = pd.DataFrame([[bool(t & set(top_of[a][:k])) for k in ks] for a, _, _, t in recs],
                       columns=[f"r@{k}" for k in ks])
    out["query"] = [r[0] for r in recs]
    out["split"] = [r[1] for r in recs]
    out["set"] = [r[2] for r in recs]
    return out


def probe(V, rows, sub, device, n=30, k=5):
    """Top-k neighbours of a fixed set of elements that have permissible values."""
    import torch
    has = np.flatnonzero(sub.vals.fillna("").str.strip().ne("").to_numpy())
    pick = np.random.default_rng(7).choice(has, min(n, len(has)), replace=False)
    S = torch.from_numpy(V[pick]).to(device).half() @ torch.from_numpy(V).to(device).half().T
    S[torch.arange(len(pick)), torch.from_numpy(pick).to(device)] = -9
    top = S.topk(k, dim=1).indices.cpu().numpy()
    return pd.DataFrame([{"query": int(rows[q]), "rank": j + 1, "neighbour": int(rows[t])}
                         for q, ts in zip(pick, top) for j, t in enumerate(ts)])


def mixing(Vs, s, seed=0):
    import umap
    from sklearn.metrics import adjusted_mutual_info_score as ami
    from sklearn.mixture import BayesianGaussianMixture
    t0 = time.time()
    U = umap.UMAP(n_components=10, n_neighbors=30, min_dist=0.0, metric="cosine",
                  random_state=seed).fit_transform(Vs).astype("float64")
    lab = BayesianGaussianMixture(n_components=300, covariance_type="full",
                                  weight_concentration_prior_type="dirichlet_process",
                                  init_params="kmeans", max_iter=300, tol=1e-3,
                                  random_state=seed).fit(U).predict(U)
    d = s.assign(cluster=lab)
    g = d.groupby("cluster")
    top = g.authority.agg(lambda x: x.value_counts(normalize=True).iloc[0])
    size = g.size()
    open_share = 1 - g.is_project.mean()
    p = d[d.is_project]
    log(f"  mixing in {time.time() - t0:.0f}s")
    return {"clusters": int(len(size)), "ami_with_source": round(ami(d.authority, d.cluster), 3),
            "elems_95pct_one_source": round(size[top >= 0.95].sum() / size.sum(), 3),
            "median_sources": float(g.authority.nunique().median()),
            "project_in_mixed": round(float((p.cluster.map(open_share) >= 0.25).mean()), 3)}


# -------------------------------------------------------------------------- main

def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--elements", required=True)
    p.add_argument("--sample", required=True, help="parquet with the topic sample's row_idx")
    p.add_argument("--out", required=True)
    p.add_argument("--recipes", nargs="+", default=list(RECIPES))
    p.add_argument("--omop-distractors", type=int, default=50_000)
    p.add_argument("--hp-umls", default=None,
                   help="raw-layer HP<->UMLS mappings.parquet (HPO's UMLS xrefs moved out of hp.obo)")
    p.add_argument("--device", default="cuda")
    p.add_argument("--no-mixing", action="store_true",
                   help="skip the topic step; the sample vectors are saved for --mixing-only")
    p.add_argument("--mixing-only", action="store_true",
                   help="topic step only, from the saved sample vectors (runs without a GPU)")
    a = p.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    if a.mixing_only:
        df = load(a.elements)
        sample = np.sort(pd.read_parquet(a.sample, columns=["row_idx"]).row_idx.to_numpy())
        s = df.iloc[sample][["authority"]].assign(is_project=lambda x: x.authority.isin(PROJECT)).reset_index(drop=True)
        mpath = out / "mixing.csv"
        done = set(pd.read_csv(mpath).recipe) if mpath.exists() else set()
        for name in a.recipes:
            f = out / f"sample_{name}.npy"
            if name in done or not f.exists():
                continue
            log(f"{name} mixing")
            row = {"recipe": name, **mixing(np.load(f).astype("float32"), s)}
            log(f"  {row}")
            pd.DataFrame([row]).to_csv(mpath, mode="a", header=not mpath.exists(), index=False)
        log("done")
        return

    df = load(a.elements)
    e = pairs(df, a.hp_umls)
    e.to_parquet(out / "pairs.parquet", index=False)
    log(f"{len(e):,} equivalence pairs: {e.groupby(['set', 'split']).size().to_dict()}")
    sample = np.sort(pd.read_parquet(a.sample, columns=["row_idx"]).row_idx.to_numpy())
    rng = np.random.default_rng(0)
    omop = df.row_idx[df.authority == "OMOP"].to_numpy()
    rows = np.unique(np.concatenate([df.row_idx[df.authority != "OMOP"].to_numpy(), sample, e.a, e.b,
                                     rng.choice(omop, a.omop_distractors, replace=False)]))
    sub = df.iloc[rows].reset_index(drop=True)
    s = df.iloc[sample][["authority"]].assign(is_project=lambda x: x.authority.isin(PROJECT)).reset_index(drop=True)
    spos = np.searchsorted(rows, sample)
    log(f"corpus {len(rows):,} elements ({(sub.authority == 'OMOP').sum():,} OMOP); topic sample {len(sample):,}")
    (out / "corpus.json").write_text(json.dumps({"rows": int(len(rows)), "model": MODEL,
                                                 "omop_distractors": a.omop_distractors}))

    enc = Encoder(a.device)
    res_path = out / "results.csv"
    done = set(pd.read_csv(res_path).recipe) if res_path.exists() else set()
    for name in a.recipes:
        if name in done:
            continue
        log(f"{name}")
        ex = [RECIPES["V1_clean" if name in WEIGHTS else name](r)
              for r in sub.sample(6, random_state=1).itertuples()]
        if name in WEIGHTS and WEIGHTS[name]:
            ex += [_answer_options(r) for r in sub[sub.vals.fillna("").str.strip() != ""].sample(4, random_state=1).itertuples()]
        for t in ex:
            log(f"  e.g. {t[:150]!r}")
        V = vectors(name, rows, sub, enc)
        h = recall(V, rows, e, a.device)
        h.assign(recipe=name).to_parquet(out / f"hits_{name}.parquet", index=False)
        row = {"recipe": name}
        for sp in ("dev", "test"):
            for k in ("r@1", "r@10", "r@64"):
                row[f"{sp}_{k}"] = round(float(h[(h.split == sp) & (h.set == "all")][k].mean()), 4)
        for st, g in h[(h.split == "test") & (h.set != "all")].groupby("set"):
            row[f"test_r@10_{st}"] = round(float(g["r@10"].mean()), 4)
        np.save(out / f"sample_{name}.npy", V[spos].astype("float16"))
        probe(V, rows, sub, a.device).to_parquet(out / f"probe_{name}.parquet", index=False)
        if not a.no_mixing:
            row.update(mixing(V[spos], s))
        log(f"  {row}")
        # Rewrite the whole file: a row's columns depend on --no-mixing, so appending could
        # put values under the wrong header.
        old = pd.read_csv(res_path) if res_path.exists() else pd.DataFrame()
        pd.concat([old, pd.DataFrame([row])], ignore_index=True).to_csv(res_path, index=False)
    log("done")


if __name__ == "__main__":
    main()
