"""Step G: Deterministic event scoring, quality penalties, topic soft quotas, and selection."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pipeline.normalize import parse_datetime
from pipeline.store import now_vn

TIER_SCORES = {
    "primary": 100.0,
    "wire": 90.0,
    "quality": 75.0,
    "aggregator": 40.0,
    "community": 25.0,
}


def compute_freshness_score(sources: list[dict[str, Any]], ref_now: datetime | None = None) -> tuple[float, bool]:
    """Compute 0..100 freshness score from newest known source timestamp."""
    now_dt = ref_now or now_vn()
    newest: datetime | None = None
    for s in sources:
        dt = parse_datetime(s.get("published_at"))
        if dt is not None and (newest is None or dt > newest):
            newest = dt
    if newest is None:
        return 40.0, False
    age_hours = max(0.0, (now_dt - newest).total_seconds() / 3600.0)
    if age_hours <= 3:
        return 100.0, True
    if age_hours <= 12:
        return 85.0, True
    if age_hours <= 24:
        return 70.0, True
    if age_hours <= 36:
        return 55.0, True
    return 35.0, True


def compute_best_tier_score(sources: list[dict[str, Any]]) -> float:
    best = 25.0
    for s in sources:
        tier = s.get("tier", "quality")
        best = max(best, TIER_SCORES.get(tier, 50.0))
    return best


def compute_event_score(
    llm_eval: dict[str, Any],
    sources: list[dict[str, Any]],
    independent_source_count: int,
    topic: str,
    settings: dict[str, Any],
    hn_score: int = 0,
    gdelt_domains: int = 0,
    ref_now: datetime | None = None,
) -> float:
    """
    Compute final 0..100 event score in code using discrete LLM 1..5 ratings + objective signals.
    """
    weights = settings.get("weights", {})
    w_llm = float(weights.get("llm_importance", 0.45))
    w_src = float(weights.get("independent_sources", 0.25))
    w_tier = float(weights.get("source_tier", 0.15))
    w_fresh = float(weights.get("freshness", 0.15))

    imp = max(1, min(5, int(llm_eval.get("importance", 3))))
    fresh_llm = max(1, min(5, int(llm_eval.get("freshness", 3))))
    impact = max(1, min(5, int(llm_eval.get("impact", 3))))
    avg_llm = (imp + fresh_llm + impact) / 3.0
    llm_component = (avg_llm / 5.0) * 100.0

    if independent_source_count <= 0:
        sources_component = 20.0
    else:
        sources_component = min(100.0, 40.0 + independent_source_count * 20.0)

    tier_component = compute_best_tier_score(sources)
    freshness_component, has_known_date = compute_freshness_score(sources, ref_now=ref_now)

    score = (
        w_llm * llm_component
        + w_src * sources_component
        + w_tier * tier_component
        + w_fresh * freshness_component
    )

    # Light community signal for Tech & AI only
    if topic == "Công nghệ & AI" and hn_score > 0 and independent_source_count >= 1:
        score += min(3.0, hn_score / 150.0)

    # Optional GDELT coverage signal
    if gdelt_domains >= 3:
        score += min(4.0, gdelt_domains * 0.5)

    # Penalties for promotional tone, missing facts, clickbait, or missing date
    if llm_eval.get("is_promotional") or llm_eval.get("is_clickbait"):
        score -= 22.0
    if llm_eval.get("lacks_facts"):
        score -= 12.0
    if not has_known_date:
        score -= 8.0

    return round(max(0.0, min(100.0, score)), 1)


def select_events_with_quotas(
    candidates: list[dict[str, Any]],
    settings: dict[str, Any],
) -> list[dict[str, Any]]:
    """Apply min_score threshold, soft per-topic quota (max_per_topic), and max_events_per_run cap."""
    min_score = float(settings.get("min_score", 60))
    max_per_topic = int(settings.get("max_per_topic", 2))
    max_events = int(settings.get("max_events_per_run", 8))

    qualified = [c for c in candidates if float(c.get("score", 0.0)) >= min_score]
    qualified.sort(key=lambda c: float(c.get("score", 0.0)), reverse=True)

    selected: list[dict[str, Any]] = []
    topic_counts: dict[str, int] = {}

    for item in qualified:
        if len(selected) >= max_events:
            break
        topic = item.get("topic", "Quốc tế")
        if topic_counts.get(topic, 0) >= max_per_topic:
            continue
        topic_counts[topic] = topic_counts.get(topic, 0) + 1
        selected.append(item)

    return selected
