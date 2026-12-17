"""Vendor and customer matching against the tenant's counterparty master (Base Standard §7.3(4)).

An OCR-read name is matched to a known counterparty only when it is clearly closer to one name
than to any other. Otherwise there is no match and the item goes to the Reviewer of Record as a
possible new counterparty - a wrong match is worse than no match.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

from azinco_worker.ocr.fields import normalise_ocr_text

MIN_SIMILARITY = 0.75  # chosen on the development set (seed 424242), never on the golden set
MIN_MARGIN = 0.05  # best match must beat the runner-up by this much


@dataclass(frozen=True)
class CounterpartyMatch:
    name: str  # the master-data name
    similarity: float  # 0..1, after normalisation


def _key(name: str) -> str:
    return "".join(ch for ch in normalise_ocr_text(name).casefold() if ch.isalnum())


def match_counterparty(
    read: str,
    known: Sequence[str],
    min_similarity: float = MIN_SIMILARITY,
    min_margin: float = MIN_MARGIN,
) -> CounterpartyMatch | None:
    """Return the known counterparty the read name refers to, or None if unclear."""
    target = _key(read)
    if not target or not known:
        return None
    scored = sorted(
        ((SequenceMatcher(None, target, _key(k)).ratio(), k) for k in known),
        key=lambda pair: pair[0],
        reverse=True,
    )
    best_score, best = scored[0]
    runner_up = scored[1][0] if len(scored) > 1 else 0.0
    if best_score < min_similarity or best_score - runner_up < min_margin:
        return None
    return CounterpartyMatch(name=best, similarity=round(best_score, 4))
