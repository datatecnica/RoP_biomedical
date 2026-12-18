"""Text normalization shared by the source normalizers."""
from __future__ import annotations


def normalize_pipe_delimited(*candidates: str | None, split_on: tuple[str, ...] = ()) -> str | None:
    """Combine synonyms into one pipe-delimited string, stripped and deduplicated.

    Each candidate is one synonym: OBO synonym lines and Athena concept_synonym
    rows already hold one name each, and names contain commas ("lymphedema,
    hereditary, II"; dm+d drug names), so they are not split. A source whose
    field is itself a delimited list names its delimiter in split_on (CDISC
    Synonym(s): "; "). '|' is the list delimiter and always separates.
    """
    seen: set[str] = set()
    out: list[str] = []
    for cand in candidates:
        if not cand:
            continue
        parts = [cand]
        for sep in split_on:
            parts = [x for p in parts for x in p.split(sep)]
        for tok in (x for p in parts for x in p.split("|")):
            tok = tok.strip()
            if tok and tok not in seen:
                seen.add(tok)
                out.append(tok)
    return "|".join(out) if out else None


def normalize_id(raw: str) -> str:
    """Strip whitespace, normalize case for vocabulary IDs.
    Examples: 'HP:0001234 ' → 'HP:0001234'; 'mondo:0005180' → 'MONDO:0005180'.
    """
    raw = raw.strip()
    if ":" in raw:
        prefix, rest = raw.split(":", 1)
        return f"{prefix.upper()}:{rest}"
    return raw
