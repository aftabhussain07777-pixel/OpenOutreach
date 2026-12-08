# linkedin/pipeline/funnel.py
"""Pure funnel math — the inverse funnel and bottleneck ranking.

Turns observed stage-transition counts into the same linear-system view used in
``docs/money_as_illusion_matrix.md``: per one completion, how much of every
upstream stage is required, and which conversion rate is the best lever.

No Django imports — everything here is a pure function of plain data so it can be
unit-tested in isolation.
"""

from __future__ import annotations

import math
from collections import defaultdict

# Canonical funnel: each stage is the next one's prerequisite.
# Values match ``linkedin.enums.ProfileState`` values.
FUNNEL_CHAIN = [
    "Qualified",
    "Ready to Connect",
    "Pending",
    "Connected",
    "Completed",
]


def transition_counts(rows) -> dict[tuple[str, str], int]:
    """Count ``(from_state, to_state)`` pairs. ``rows`` = iterable of pairs."""
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for from_state, to_state in rows:
        counts[(from_state or "", to_state)] += 1
    return dict(counts)


def outflow_counts(counts: dict[tuple[str, str], int]) -> dict[str, int]:
    """Total transitions leaving each state."""
    out: dict[str, int] = defaultdict(int)
    for (from_state, _to), n in counts.items():
        out[from_state] += n
    return dict(out)


def conversion_rates(
    counts: dict[tuple[str, str], int],
    chain: list[str] | None = None,
) -> dict[tuple[str, str], float]:
    """Forward rate for each consecutive chain pair ``(i -> i+1)``.

    rate = count(i -> i+1) / count(all transitions leaving i). Missing pairs
    yield 0.0 (the stage never advanced in the observed data).
    """
    chain = chain or FUNNEL_CHAIN
    out = outflow_counts(counts)
    rates: dict[tuple[str, str], float] = {}
    for src, dst in zip(chain, chain[1:]):
        denom = out.get(src, 0)
        rates[(src, dst)] = (counts.get((src, dst), 0) / denom) if denom else 0.0
    return rates


def inverse_funnel(
    rates: dict[tuple[str, str], float],
    chain: list[str] | None = None,
) -> dict[str, float]:
    """Required volume at every stage to yield one completion.

    Walks the chain backwards: ``need[i] = need[i+1] / rate(i -> i+1)``. A zero
    rate makes every upstream requirement infinite (the chain is broken there).
    """
    chain = chain or FUNNEL_CHAIN
    needed: dict[str, float] = {chain[-1]: 1.0}
    for src, dst in reversed(list(zip(chain, chain[1:]))):
        r = rates.get((src, dst), 0.0)
        needed[src] = (needed[dst] / r) if r > 0 else math.inf
    return needed


def bottleneck_ranking(
    rates: dict[tuple[str, str], float],
    chain: list[str] | None = None,
    boost: float = 1.10,
) -> list[tuple[str, str, float]]:
    """Rank chain transitions by how much a ``boost`` improves top-of-funnel load.

    For each pair, raise its rate by ``boost`` and measure the % drop in the
    requirement at ``chain[0]``. Returns ``(src, dst, pct_reduction)`` sorted
    highest-impact first. In a pure chain every link has equal leverage — the
    absolute rate (``weakest_link``) is the tiebreaker the command prints.
    """
    chain = chain or FUNNEL_CHAIN
    base = inverse_funnel(rates, chain)[chain[0]]
    ranked: list[tuple[str, str, float]] = []
    for pair in zip(chain, chain[1:]):
        if base in (0.0, math.inf) or not math.isfinite(base):
            ranked.append((pair[0], pair[1], 0.0))
            continue
        boosted = dict(rates)
        boosted[pair] = boosted.get(pair, 0.0) * boost
        new = inverse_funnel(boosted, chain)[chain[0]]
        pct = ((base - new) / base * 100.0) if math.isfinite(new) else 0.0
        ranked.append((pair[0], pair[1], pct))
    ranked.sort(key=lambda row: row[2], reverse=True)
    return ranked


def weakest_link(
    rates: dict[tuple[str, str], float],
    chain: list[str] | None = None,
) -> tuple[str, str, float]:
    """The chain pair with the lowest (non-zero) conversion rate."""
    chain = chain or FUNNEL_CHAIN
    pairs = [(s, d, rates.get((s, d), 0.0)) for s, d in zip(chain, chain[1:])]
    return min(pairs, key=lambda row: row[2])
