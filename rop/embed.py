"""Embedding pipeline.

Wraps a sentence-transformer model to encode RoP element search_text into
dense vectors, and builds a FAISS index over them for fast approximate
nearest-neighbor retrieval.

Releases use SapBERT (cambridgeltl/SapBERT-from-PubMedBERT-fulltext,
DEFAULT_MODEL): PubMedBERT fine-tuned on UMLS synonyms, mean pooling,
L2-normalised, 768-d. v2026.12 encodes each element as two texts
(two_view_texts, encode_two_view) averaged into one vector. The FAISS index
holds active elements only (build_faiss_index ids = row numbers).
(The v2026.04 sprint plan named BioLORD-2023; the releases shipped SapBERT.)

For domain-agnostic (non-biomedical) deployments, swap to a general-purpose
model like sentence-transformers/all-MiniLM-L6-v2.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import numpy as np

from rop.schema import RoPElement, compose_search_text


# Recommended models, in order of preference for biomedical use
DEFAULT_MODEL = "cambridgeltl/SapBERT-from-PubMedBERT-fulltext"
DEFAULT_DIM = 768  # SapBERT hidden size; released bundles store 768-dim vectors unprojected
DEFAULT_BATCH_SIZE = 64


@dataclass
class EmbeddingConfig:
    model_name: str = DEFAULT_MODEL
    batch_size: int = DEFAULT_BATCH_SIZE
    normalize: bool = True
    device: str | None = None  # None → auto


def encode_elements(
    elements: Iterable[RoPElement],
    config: EmbeddingConfig | None = None,
) -> np.ndarray:
    """Encode a sequence of RoP elements into an (N, dim) float32 matrix.

    Side effect: populates element.search_text if not already set.
    """
    config = config or EmbeddingConfig()
    elements_list = list(elements)
    texts: list[str] = []
    for elem in elements_list:
        if not elem.search_text:
            elem.search_text = compose_search_text(elem)
        texts.append(elem.search_text)
    return encode_texts(texts, config)


def encode_texts(
    texts: list[str],
    config: EmbeddingConfig | None = None,
    log_every: int | None = None,
) -> np.ndarray:
    """Encode plain strings into an (N, dim) float32 matrix.

    Models that are not sentence-transformers checkpoints (e.g. SapBERT) get
    sentence-transformers' default mean pooling, which is what the released
    vectors used.

    log_every: encode in chunks of this many texts and log progress, rate and
    ETA after each one (one line per chunk, readable in non-interactive logs
    such as kubectl/k9s). None shows the usual tqdm bar instead.
    """
    import logging
    import time

    config = config or EmbeddingConfig()
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(config.model_name, device=config.device)

    def run(chunk: list[str], bar: bool) -> np.ndarray:
        return model.encode(chunk, batch_size=config.batch_size, convert_to_numpy=True,
                            normalize_embeddings=config.normalize, show_progress_bar=bar)

    if not log_every:
        return run(texts, True).astype("float32", copy=False)

    log = logging.getLogger("rop.embed")
    n, t0, parts = len(texts), time.time(), []
    for i in range(0, n, log_every):
        parts.append(run(texts[i:i + log_every], False))
        done = min(i + log_every, n)
        rate = done / max(time.time() - t0, 1e-9)
        eta = int((n - done) / rate) if rate else 0
        log.info("encoded %s/%s (%d%%)  %s/s  ETA %dm%02ds", f"{done:,}", f"{n:,}",
                 100 * done // n, f"{rate:,.0f}", eta // 60, eta % 60)
    return np.vstack(parts).astype("float32", copy=False)


_CODE_LIKE = re.compile(r"[a-z][A-Z]|_|\d")
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def _code_like(s: str) -> bool:
    """A single token with camelCase, an underscore or a digit: a variable name, not a name."""
    return " " not in s and bool(_CODE_LIKE.search(s))


def _tidy(s: str | None) -> str:
    if not isinstance(s, str) or s.strip() in ("", "None"):
        return ""
    s = _MD_LINK.sub(r"\1", s).replace("`", "").replace("�", "")
    return re.sub(r"\s+", " ", s).strip()


def clean_search_text(
    item: str | None,
    description: str | None,
    alternate_names: str | None = None,
    max_synonyms: int = 3,
) -> str:
    """search_text without codes or source names: "name; synonym; synonym. description".

    name is item unless it is missing or code-like; synonyms come from the
    pipe-delimited alternate_names, skipping code-like ones; the description
    is added only when it differs from the name. Markdown links, backticks,
    line breaks and U+FFFD are removed. Same recipe for every source.
    """
    item, desc = _tidy(item), _tidy(description)
    name = item if item and not _code_like(item) else ""
    seen = {name.lower()} if name else set()
    syns: list[str] = []
    for s in (alternate_names if isinstance(alternate_names, str) else "").split("|"):
        s = _tidy(s)
        if s and not _code_like(s) and s.lower() not in seen:
            seen.add(s.lower())
            syns.append(s)
            if len(syns) == max_synonyms:
                break
    head = "; ".join([name, *syns] if name else syns)
    if desc and desc.lower() not in seen:
        return f"{head}. {desc}" if head else desc
    return head or desc or item


def two_view_texts(
    item: str | None,
    description: str | None,
    alternate_names: str | None = None,
    max_synonyms: int = 3,
) -> tuple[str, str]:
    """The two texts of the two-view search text (V8 in the search-text ablation).

    First: "name; synonym; synonym" as in clean_search_text, or the
    description when there is no usable name. Second: the description, only
    when there is a name and the description says something else ("" if not).
    encode_two_view encodes both and averages them into one vector.
    """
    item, desc = _tidy(item), _tidy(description)
    name = item if item and not _code_like(item) else ""
    seen = {name.lower()}
    out = [name] if name else []
    for s in (alternate_names if isinstance(alternate_names, str) else "").split("|"):
        s = _tidy(s)
        if s and not _code_like(s) and s.lower() not in seen and len(out) < max_synonyms + 1:
            seen.add(s.lower())
            out.append(s)
    head = "; ".join(out)
    second = desc if head and desc and desc.lower() != head.lower() else ""
    return head or desc or item, second


def encode_two_view(
    first: list[str],
    second: list[str],
    config: EmbeddingConfig | None = None,
    log_every: int | None = None,
) -> np.ndarray:
    """One L2-normalised vector per element: the normalised encoding of `first`,
    plus that of `second` where it is not empty, renormalised."""
    config = config or EmbeddingConfig()
    if not config.normalize:
        raise ValueError("encode_two_view needs normalised encodings")
    v = encode_texts([t or " " for t in first], config, log_every=log_every)
    idx = np.array([i for i, t in enumerate(second) if t], dtype=np.int64)
    if len(idx):
        v[idx] += encode_texts([second[i] for i in idx], config, log_every=log_every)
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    return v


def train_ivf_centroids(
    vectors: np.ndarray,
    n_lists: int,
    device: str = "cuda",
    niter: int = 25,
    max_points_per_centroid: int = 256,
    seed: int = 1234,
) -> np.ndarray:
    """Spherical k-means on GPU with torch: IVF cell centres for inner-product search.

    Follows FAISS's defaults for IVF training (sample of at most 256 points
    per centre, 25 iterations, centres re-normalised; an empty cell keeps its
    previous centre). Pass the result to build_faiss_index(centroids=...).
    Much faster than FAISS's CPU k-means at RoP scale (seconds vs ~15 min).
    """
    import logging

    import torch

    log = logging.getLogger("rop.embed")
    rng = np.random.default_rng(seed)
    n = len(vectors)
    m = min(n, n_lists * max_points_per_centroid)
    sample = np.sort(rng.choice(n, m, replace=False))
    x = torch.from_numpy(np.ascontiguousarray(vectors[sample], dtype=np.float32)).to(device)
    c = x[torch.from_numpy(rng.choice(m, n_lists, replace=False)).to(device)].clone()
    assign = torch.empty(m, dtype=torch.long, device=device)
    for it in range(niter):
        for i in range(0, m, 65536):
            assign[i:i + 65536] = (x[i:i + 65536] @ c.T).argmax(1)
        sums = torch.zeros_like(c).index_add_(0, assign, x)
        counts = torch.bincount(assign, minlength=n_lists)
        new = torch.nn.functional.normalize(sums, dim=1)
        empty = counts == 0
        new[empty] = c[empty]
        c = new
        if it in (0, niter - 1) or (it + 1) % 5 == 0:
            log.info("k-means %d/%d on %s points: %d empty cells", it + 1, niter, f"{m:,}", int(empty.sum()))
    return c.float().cpu().numpy()


def build_faiss_index(
    vectors: np.ndarray,
    use_ivf: bool = False,
    ivf_lists: int = 200,
    centroids: np.ndarray | None = None,
    ids: np.ndarray | None = None,
) -> "faiss.Index":  # type: ignore[name-defined]
    """Build a FAISS index over a vector matrix.

    For RoP-scale data (~3M rows), IndexFlatIP is fast enough on a modern
    machine and gives exact results. Set use_ivf=True for larger collections
    where approximate search is acceptable. With centroids (e.g. from
    train_ivf_centroids) the IVF cells are taken as given instead of trained.
    With ids (row numbers), only those rows are added, under their row number,
    so search results still index elements.parquet directly.
    """
    import faiss

    if vectors.dtype != np.float32:
        vectors = vectors.astype("float32", copy=False)

    dim = vectors.shape[1]

    if use_ivf:
        quantizer = faiss.IndexFlatIP(dim)
        index = faiss.IndexIVFFlat(quantizer, dim, ivf_lists, faiss.METRIC_INNER_PRODUCT)
        if centroids is not None:
            if centroids.shape != (ivf_lists, dim):
                raise ValueError(f"centroids shape {centroids.shape} != ({ivf_lists}, {dim})")
            quantizer.add(np.ascontiguousarray(centroids, dtype=np.float32))
            index.is_trained = True
        else:
            index.train(vectors if ids is None else vectors[ids])
        if ids is None:
            index.add(vectors)
        else:
            index.add_with_ids(np.ascontiguousarray(vectors[ids]), ids.astype("int64"))
    else:
        index = faiss.IndexFlatIP(dim)
        if ids is None:
            index.add(vectors)
        else:
            index = faiss.IndexIDMap(index)
            index.add_with_ids(np.ascontiguousarray(vectors[ids]), ids.astype("int64"))

    return index


def save_faiss_index(index: "faiss.Index", path: Path | str) -> None:  # type: ignore[name-defined]
    import faiss

    faiss.write_index(index, str(path))


def load_faiss_index(path: Path | str) -> "faiss.Index":  # type: ignore[name-defined]
    import faiss

    return faiss.read_index(str(path))


def search(
    index: "faiss.Index",  # type: ignore[name-defined]
    query_vectors: np.ndarray,
    k: int = 10,
) -> tuple[np.ndarray, np.ndarray]:
    """Return (scores, indices) for top-k matches.

    Scores are inner products (== cosine when vectors are normalized).
    """
    if query_vectors.dtype != np.float32:
        query_vectors = query_vectors.astype("float32", copy=False)
    if query_vectors.ndim == 1:
        query_vectors = query_vectors.reshape(1, -1)
    return index.search(query_vectors, k)


def encode_query(
    text: str,
    config: EmbeddingConfig | None = None,
) -> np.ndarray:
    """Encode a single string query for retrieval."""
    config = config or EmbeddingConfig()
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(config.model_name, device=config.device)
    vec = model.encode(
        [text],
        convert_to_numpy=True,
        normalize_embeddings=config.normalize,
    )
    return vec.astype("float32", copy=False)
