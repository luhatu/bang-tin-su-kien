"""Steps E & F: Semantic clustering, matching against active events, syndication detection, and independent source counting."""

from __future__ import annotations

import math
from datetime import timedelta
from typing import Any

from pipeline.normalize import (
    detect_wire_syndication,
    jaccard_similarity,
    lexical_similarity,
    parse_datetime,
    text_shingles,
)


def cosine_similarity(vec_a: list[float] | None, vec_b: list[float] | None) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for a, b in zip(vec_a, vec_b):
        dot += a * b
        norm_a += a * a
        norm_b += b * b
    denom = math.sqrt(norm_a) * math.sqrt(norm_b)
    if denom == 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / denom))


def mean_vector(vectors: list[list[float]]) -> list[float] | None:
    valid = [v for v in vectors if v]
    if not valid:
        return None
    dim = len(valid[0])
    sums = [0.0] * dim
    count = 0
    for v in valid:
        if len(v) != dim:
            continue
        for i, val in enumerate(v):
            sums[i] += val
        count += 1
    if count == 0:
        return None
    return [round(s / count, 4) for s in sums]


def _within_time_window(pub_a: str | None, pub_b: str | None, window_hours: int) -> bool:
    dt_a = parse_datetime(pub_a)
    dt_b = parse_datetime(pub_b)
    if dt_a is None or dt_b is None:
        return True
    return abs(dt_a - dt_b) <= timedelta(hours=window_hours)


def article_pair_similarity(art_a: dict[str, Any], art_b: dict[str, Any], clustering_quality: str) -> float:
    if clustering_quality == "semantic" and art_a.get("embedding") and art_b.get("embedding"):
        return cosine_similarity(art_a["embedding"], art_b["embedding"])
    text_a = f"{art_a.get('title', '')} {art_a.get('summary', '')}"
    text_b = f"{art_b.get('title', '')} {art_b.get('summary', '')}"
    return lexical_similarity(text_a, text_b)


def cluster_new_articles(
    articles: list[dict[str, Any]],
    settings: dict[str, Any],
    clustering_quality: str = "semantic",
) -> list[dict[str, Any]]:
    """Group new articles into candidate event clusters using similarity + time-window constraints."""
    if not articles:
        return []

    high_thresh = float(settings.get("similarity_same_event", 0.80))
    # In degraded lexical mode, require stronger lexical overlap before merging to avoid false merges
    merge_thresh = high_thresh if clustering_quality == "semantic" else max(0.45, high_thresh - 0.25)
    time_window = int(settings.get("cluster_time_window_hours", 72))

    # Sort newest first (unknown published_at last) so representative anchor is fresh
    ordered = sorted(
        articles,
        key=lambda a: (a.get("published_at") is not None, a.get("published_at") or ""),
        reverse=True,
    )

    clusters: list[dict[str, Any]] = []
    for art in ordered:
        best_cluster = None
        best_sim = -1.0

        for cl in clusters:
            anchor = cl["articles"][0]
            if not _within_time_window(art.get("published_at"), anchor.get("published_at"), time_window):
                continue
            if clustering_quality == "semantic" and cl.get("centroid") and art.get("embedding"):
                sim = cosine_similarity(art["embedding"], cl["centroid"])
            else:
                sim = max(article_pair_similarity(art, member, "degraded") for member in cl["articles"][:3])
            if sim >= merge_thresh and sim > best_sim:
                best_sim = sim
                best_cluster = cl

        if best_cluster is not None:
            best_cluster["articles"].append(art)
            vecs = [a["embedding"] for a in best_cluster["articles"] if a.get("embedding")]
            best_cluster["centroid"] = mean_vector(vecs)
        else:
            clusters.append(
                {
                    "cluster_id": f"clu_{len(clusters) + 1:03d}",
                    "articles": [art],
                    "centroid": art.get("embedding"),
                }
            )

    return clusters


def cluster_to_event_similarity(
    cluster: dict[str, Any],
    event: dict[str, Any],
    event_vector: list[float] | None,
    clustering_quality: str,
) -> float:
    if clustering_quality == "semantic" and cluster.get("centroid") and event_vector:
        return cosine_similarity(cluster["centroid"], event_vector)
    cl_text = " ".join(f"{a.get('title', '')} {a.get('summary', '')}" for a in cluster["articles"][:2])
    ev_text = f"{event.get('headline', '')} {event.get('summary', '')}"
    return lexical_similarity(cl_text, ev_text)


def has_substantive_new_info(cluster: dict[str, Any], existing_event: dict[str, Any]) -> bool:
    """Heuristic check whether a matching cluster introduces new facts or is merely a repost/rewording."""
    ev_text = f"{existing_event.get('headline', '')} {existing_event.get('summary', '')}"
    ev_shingles = text_shingles(ev_text, k=3)
    newest_cl_dt = None
    for art in cluster["articles"]:
        dt = parse_datetime(art.get("published_at"))
        if dt is not None and (newest_cl_dt is None or dt > newest_cl_dt):
            newest_cl_dt = dt
    ev_dt = parse_datetime(existing_event.get("last_updated_at"))

    if newest_cl_dt is not None and ev_dt is not None and (newest_cl_dt - ev_dt) <= timedelta(hours=3):
        return False

    cl_text = " ".join(f"{a.get('title', '')} {a.get('summary', '')}" for a in cluster["articles"][:2])
    cl_shingles = text_shingles(cl_text, k=3)
    overlap = jaccard_similarity(ev_shingles, cl_shingles)
    return overlap < 0.35


def match_clusters_to_existing_events(
    clusters: list[dict[str, Any]],
    existing_events: list[dict[str, Any]],
    event_vectors: dict[str, Any],
    settings: dict[str, Any],
    clustering_quality: str = "semantic",
) -> dict[str, Any]:
    """
    Three-zone decision against existing events:
      - >= similarity_same_event -> direct match (repost or substantive update)
      - [similarity_ambiguous_low, similarity_same_event) -> ambiguous pairs for single batched LLM arbitration
      - < similarity_ambiguous_low -> brand new event candidate
    """
    high_thresh = float(settings.get("similarity_same_event", 0.80))
    low_thresh = float(settings.get("similarity_ambiguous_low", 0.70))
    if clustering_quality != "semantic":
        high_thresh = 0.55
        low_thresh = 0.35
    time_window = int(settings.get("cluster_time_window_hours", 72))

    direct_matches: list[dict[str, Any]] = []
    ambiguous_pairs: list[dict[str, Any]] = []
    new_clusters: list[dict[str, Any]] = []

    for cl in clusters:
        best_event = None
        best_sim = -1.0
        cl_pub = cl["articles"][0].get("published_at")

        for evt in existing_events:
            if not _within_time_window(cl_pub, evt.get("last_updated_at"), time_window):
                continue
            vec_rec = event_vectors.get(evt["id"])
            vec = vec_rec.get("vector") if isinstance(vec_rec, dict) else None
            sim = cluster_to_event_similarity(cl, evt, vec, clustering_quality)
            if sim > best_sim:
                best_sim = sim
                best_event = evt

        if best_event is not None and best_sim >= high_thresh:
            direct_matches.append(
                {
                    "cluster": cl,
                    "event": best_event,
                    "similarity": round(best_sim, 4),
                    "has_new_development": has_substantive_new_info(cl, best_event),
                }
            )
        elif best_event is not None and best_sim >= low_thresh:
            ambiguous_pairs.append(
                {
                    "pair_id": f"pair_{len(ambiguous_pairs) + 1:03d}",
                    "cluster": cl,
                    "event": best_event,
                    "similarity": round(best_sim, 4),
                }
            )
        else:
            new_clusters.append(cl)

    return {
        "direct_matches": direct_matches,
        "ambiguous_pairs": ambiguous_pairs,
        "new_clusters": new_clusters,
    }


def _detect_cluster_attribution(art: dict[str, Any], earlier_names: list[str]) -> str | None:
    """Detect if article title/lead explicitly cites another source in the same cluster."""
    snippet = f"{art.get('title', '')} {art.get('summary', '')[:300]}".lower()
    for orig_name in earlier_names:
        base_name = orig_name.split(" ")[0].lower() if len(orig_name) > 12 else orig_name.lower()
        target = orig_name.lower()
        for pat_prefix in ("theo ", "dẫn từ ", "nguồn ", "according to ", "cites ", "via ", "reported by "):
            if f"{pat_prefix}{target}" in snippet or (len(base_name) >= 4 and f"{pat_prefix}{base_name}" in snippet):
                return orig_name
    return None


def annotate_syndication_and_count_sources(articles: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """
    Step F: Detect syndicated wire copies, explicit attributions, and near-identical descriptions.
    Returns (formatted_sources, independent_source_count).
    Note: 'community' and 'aggregator' tiers NEVER count as independent confirmation.
    """
    tier_rank = {"primary": 5, "wire": 4, "quality": 3, "aggregator": 2, "community": 1}
    sorted_arts = sorted(articles, key=lambda a: tier_rank.get(a.get("tier", "quality"), 0), reverse=True)

    formatted_sources: list[dict[str, Any]] = []
    independent_groups: list[tuple[str, set[str]]] = []
    seen_wire_agencies: dict[str, str] = {}
    seen_source_names: set[str] = set()
    earlier_names: list[str] = []
    independent_count = 0

    for idx, art in enumerate(sorted_arts):
        tier = art.get("tier", "quality")
        src_name = art.get("source_name", "Nguồn tin")
        wire = detect_wire_syndication(
            art.get("title", ""),
            art.get("summary", ""),
            art.get("prefetched_body", ""),
        )
        shingles = text_shingles(f"{art.get('title', '')} {art.get('summary', '')}", k=4)

        syndicated_from: str | None = None
        if wire and wire in seen_wire_agencies:
            syndicated_from = wire
        elif wire:
            seen_wire_agencies[wire] = src_name

        if syndicated_from is None and earlier_names:
            syndicated_from = _detect_cluster_attribution(art, earlier_names)

        if syndicated_from is None and shingles:
            for prev_name, prev_shingles in independent_groups:
                if jaccard_similarity(shingles, prev_shingles) >= 0.45:
                    syndicated_from = prev_name
                    break

        is_confirming_tier = tier in ("primary", "wire", "quality")
        if is_confirming_tier and syndicated_from is None and src_name not in seen_source_names:
            independent_count += 1
            seen_source_names.add(src_name)
            if shingles:
                independent_groups.append((src_name, shingles))

        earlier_names.append(src_name)
        role = "primary" if idx == 0 and is_confirming_tier else "supporting"
        formatted_sources.append(
            {
                "name": src_name,
                "url": art["url"],
                "tier": tier,
                "published_at": art.get("published_at"),
                "role": role,
                "syndicated_from": syndicated_from,
            }
        )

    if formatted_sources and not any(s["role"] == "primary" for s in formatted_sources):
        formatted_sources[0]["role"] = "primary"

    return formatted_sources, independent_count


def build_corroboration_note(sources: list[dict[str, Any]], independent_count: int) -> str | None:
    """Build a strictly factual 1-sentence note when syndication or multi-source independence is observed."""
    syndicated_pairs = [
        f"{s['name']} dẫn lại từ {s['syndicated_from']}"
        for s in sources
        if s.get("syndicated_from")
    ]
    independent_names = [
        s["name"]
        for s in sources
        if s.get("tier") in ("primary", "wire", "quality") and not s.get("syndicated_from")
    ]
    # Deduplicate preserving order
    unique_ind = list(dict.fromkeys(independent_names))

    if syndicated_pairs:
        ind_part = f" Nguồn độc lập thật sự: {', '.join(unique_ind)}." if unique_ind else ""
        return f"{'; '.join(syndicated_pairs[:2])}.{ind_part}".strip()
    if independent_count >= 2 and len(unique_ind) >= 2:
        return f"Có {independent_count} nguồn độc lập đưa tin ({', '.join(unique_ind[:3])})."
    return None
