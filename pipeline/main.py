"""Main pipeline orchestrator (Steps A through K) for Bảng Tin Sự Kiện."""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from typing import Any

from pipeline.cluster import (
    annotate_syndication_and_count_sources,
    cluster_new_articles,
    match_clusters_to_existing_events,
    mean_vector,
)
from pipeline.collect import collect_all_sources, fetch_gdelt_signal
from pipeline.embed import attach_embeddings
from pipeline.extract import enrich_top_events_with_fulltext
from pipeline.llm import (
    LLMUsageTracker,
    arbitrate_ambiguous_pairs,
    edit_events_digest_llm,
    rank_candidates_llm,
)
from pipeline.normalize import is_promotional_or_low_quality
from pipeline.rank import compute_event_score, select_events_with_quotas
from pipeline.store import (
    format_iso_vn,
    now_vn,
    prune_events,
    prune_seen_cache,
    read_json_safe,
    redact_secrets,
    validate_events_payload,
    write_daily_history,
    write_json_atomic,
)
from pipeline.verify import assign_confidence, verify_edited_event


def _make_event_id(seed_text: str, now_str: str) -> str:
    date_part = now_str[:10].replace("-", "")
    digest = hashlib.sha256(f"{seed_text}|{now_str}".encode("utf-8")).hexdigest()[:6]
    return f"evt_{date_part}_{digest}"


def _merge_sources(existing_sources: list[dict[str, Any]], new_sources: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    by_url: dict[str, dict[str, Any]] = {}
    for s in existing_sources:
        by_url[s["url"]] = dict(s)
    for s in new_sources:
        if s["url"] not in by_url:
            copy_s = dict(s)
            copy_s["role"] = "supporting"
            by_url[s["url"]] = copy_s

    merged = list(by_url.values())
    independent = 0
    seen_names: set[str] = set()
    for s in merged:
        if s.get("tier") in ("primary", "wire", "quality") and not s.get("syndicated_from"):
            if s["name"] not in seen_names:
                seen_names.add(s["name"])
                independent += 1
    return merged, independent


def _append_run_log(logs_dir: Path, run_record: dict[str, Any]) -> None:
    log_path = logs_dir / "latest-run.json"
    prev = read_json_safe(log_path, {})
    history = prev.get("recent_runs", []) if isinstance(prev, dict) else []
    if not isinstance(history, list):
        history = []

    compact = {
        "ran_at": run_record["ran_at"],
        "status": run_record["status"],
        "collected_count": run_record["collected_count"],
        "new_articles_count": run_record["new_articles_count"],
        "new_events": run_record["events_new"],
        "updated_events": run_record["events_updated"],
        "models_used": run_record["models_used"],
    }
    history = [compact] + history[:9]
    payload = dict(run_record)
    payload["recent_runs"] = history
    write_json_atomic(log_path, payload)


def run_pipeline(
    root_dir: Path,
    dry_run: bool = False,
) -> dict[str, Any]:
    config_dir = root_dir / "config"
    data_dir = root_dir / "data"
    logs_dir = root_dir / "logs"

    settings = read_json_safe(config_dir / "settings.json", {})
    sources_doc = read_json_safe(config_dir / "sources.json", {"sources": []})
    sources_cfg = sources_doc.get("sources", [])

    events_path = data_dir / "events.json"
    seen_path = data_dir / "cache" / "seen.json"
    history_dir = data_dir / "history"

    ref_now = now_vn()
    now_iso = format_iso_vn(ref_now)
    retention_days = int(settings.get("retention_days", 21))

    existing_events_doc = read_json_safe(
        events_path,
        {"generated_at": now_iso, "last_run_status": "no_change", "events": []},
    )
    existing_events = prune_events(existing_events_doc.get("events", []), retention_days, ref_now=ref_now)

    seen_doc = read_json_safe(seen_path, {"updated_at": now_iso, "articles": {}, "event_vectors": {}})
    seen_doc = prune_seen_cache(seen_doc, retention_days, ref_now=ref_now)
    seen_articles: dict[str, Any] = seen_doc["articles"]
    event_vectors: dict[str, Any] = seen_doc["event_vectors"]
    is_first_run = len(seen_articles) == 0

    run_log: dict[str, Any] = {
        "ran_at": now_iso,
        "status": "failed",
        "sources": {},
        "collected_count": 0,
        "new_articles_count": 0,
        "filtered_articles_count": 0,
        "clusters_count": 0,
        "ambiguous_pairs_count": 0,
        "events_new": 0,
        "events_updated": 0,
        "events_unchanged": len(existing_events),
        "clustering_quality": "semantic",
        "models_used": [],
        "llm_calls": {"gemini": 0, "openrouter": 0},
        "errors": [],
    }

    # Step A: Collect
    collected, source_stats = collect_all_sources(sources_cfg, settings, is_first_run=is_first_run)
    run_log["sources"] = source_stats
    run_log["collected_count"] = len(collected)

    # Step B: Exact URL deduplication against seen.json and within batch
    seen_in_batch: set[str] = set()
    unseen_articles: list[dict[str, Any]] = []
    for art in collected:
        h = art["url_hash"]
        if h in seen_articles or h in seen_in_batch:
            continue
        seen_in_batch.add(h)
        unseen_articles.append(art)

    run_log["new_articles_count"] = len(unseen_articles)
    if not unseen_articles:
        run_log["status"] = "no_change"
        if not dry_run:
            _append_run_log(logs_dir, run_log)
            # Keep existing events untouched when no new items arrived
        return run_log

    # Step C: Non-AI prefilter
    filtered_articles: list[dict[str, Any]] = []
    for art in unseen_articles:
        if is_promotional_or_low_quality(art["title"], art.get("summary", ""), art["url"]):
            seen_articles[art["url_hash"]] = {
                "title": art["title"][:120],
                "first_seen": now_iso,
                "event_id": None,
                "filtered": True,
            }
            continue
        filtered_articles.append(art)

    run_log["filtered_articles_count"] = len(filtered_articles)
    if not filtered_articles:
        run_log["status"] = "no_change"
        if not dry_run:
            write_json_atomic(seen_path, seen_doc)
            _append_run_log(logs_dir, run_log)
        return run_log

    # Step D: Multilingual Embedding
    clustering_quality = attach_embeddings(filtered_articles, seen_articles, settings)
    run_log["clustering_quality"] = clustering_quality

    # Step E: Cluster & Match to existing events
    clusters = cluster_new_articles(filtered_articles, settings, clustering_quality=clustering_quality)
    run_log["clusters_count"] = len(clusters)

    match_res = match_clusters_to_existing_events(
        clusters,
        existing_events,
        event_vectors,
        settings,
        clustering_quality=clustering_quality,
    )
    ambiguous_pairs = match_res["ambiguous_pairs"]
    run_log["ambiguous_pairs_count"] = len(ambiguous_pairs)

    tracker = LLMUsageTracker(settings)

    try:
        # Optional LLM Call #1: Arbitrate ambiguous pairs
        arbitration = arbitrate_ambiguous_pairs(ambiguous_pairs, settings, tracker) if ambiguous_pairs else {}

        events_by_id: dict[str, dict[str, Any]] = {
            e["id"]: dict(e, status="unchanged") for e in existing_events
        }

        candidates_for_ranking: list[dict[str, Any]] = []
        repost_attached_count = 0

        def _attach_repost(cl: dict[str, Any], evt_id: str) -> None:
            nonlocal repost_attached_count
            evt = events_by_id[evt_id]
            new_sources, _ = annotate_syndication_and_count_sources(cl["articles"])
            merged_sources, ind_cnt = _merge_sources(evt["sources"], new_sources)
            evt["sources"] = merged_sources
            evt["independent_source_count"] = ind_cnt
            evt["confidence"] = assign_confidence(merged_sources, ind_cnt)
            repost_attached_count += 1
            for a in cl["articles"]:
                seen_articles[a["url_hash"]] = {
                    "title": a["title"][:120],
                    "first_seen": now_iso,
                    "event_id": evt_id,
                    "embedding": a.get("embedding"),
                }

        for dm in match_res["direct_matches"]:
            cl = dm["cluster"]
            evt_id = dm["event"]["id"]
            if dm["has_new_development"]:
                candidates_for_ranking.append(
                    {
                        "candidate_id": cl["cluster_id"],
                        "articles": cl["articles"],
                        "centroid": cl.get("centroid"),
                        "topic_hint": dm["event"].get("topic", "Quốc tế"),
                        "existing_event": dm["event"],
                    }
                )
            else:
                _attach_repost(cl, evt_id)

        for pair in ambiguous_pairs:
            cl = pair["cluster"]
            evt_id = pair["event"]["id"]
            decision = arbitration.get(pair["pair_id"], {"same_event": False, "has_new_development": False})
            if decision["same_event"] and not decision["has_new_development"]:
                _attach_repost(cl, evt_id)
            elif decision["same_event"] and decision["has_new_development"]:
                candidates_for_ranking.append(
                    {
                        "candidate_id": cl["cluster_id"],
                        "articles": cl["articles"],
                        "centroid": cl.get("centroid"),
                        "topic_hint": pair["event"].get("topic", "Quốc tế"),
                        "existing_event": pair["event"],
                    }
                )
            else:
                candidates_for_ranking.append(
                    {
                        "candidate_id": cl["cluster_id"],
                        "articles": cl["articles"],
                        "centroid": cl.get("centroid"),
                        "topic_hint": cl["articles"][0].get("topic_hint", "Quốc tế"),
                        "existing_event": None,
                    }
                )

        for cl in match_res["new_clusters"]:
            candidates_for_ranking.append(
                {
                    "candidate_id": cl["cluster_id"],
                    "articles": cl["articles"],
                    "centroid": cl.get("centroid"),
                    "topic_hint": cl["articles"][0].get("topic_hint", "Quốc tế"),
                    "existing_event": None,
                }
            )

        # If all clusters were reposts of existing events, finish cleanly without ranking/editing calls
        if not candidates_for_ranking:
            final_events = sorted(events_by_id.values(), key=lambda e: float(e.get("score", 0.0)), reverse=True)
            payload = {
                "generated_at": now_iso,
                "last_run_status": "published" if repost_attached_count > 0 else "no_change",
                "events": final_events,
            }
            if not dry_run and validate_events_payload(payload):
                write_json_atomic(events_path, payload)
                write_daily_history(history_dir, payload, int(settings.get("display_window_hours", 48)), ref_now=ref_now)
                write_json_atomic(seen_path, seen_doc)
            run_log["status"] = payload["last_run_status"]
            run_log["llm_calls"] = tracker.calls
            run_log["models_used"] = tracker.models_used
            if not dry_run:
                _append_run_log(logs_dir, run_log)
            return run_log

        # Step F & G: Prepare source counts and run LLM Call #2 (Ranking)
        max_rank = int(settings.get("max_clusters_for_ranking", 25))
        # Pre-sort candidates by source count & tier so LLM sees strongest candidates first
        candidates_for_ranking.sort(key=lambda c: len(c["articles"]), reverse=True)
        rank_pool = candidates_for_ranking[:max_rank]

        llm_rankings = rank_candidates_llm(rank_pool, settings, tracker)

        last_gdelt_ts = 0.0
        scored_candidates: list[dict[str, Any]] = []
        for cand in rank_pool:
            formatted_sources, ind_cnt = annotate_syndication_and_count_sources(cand["articles"])
            eval_obj = llm_rankings.get(cand["candidate_id"], {"importance": 3, "freshness": 3, "impact": 3})
            topic = eval_obj.get("topic") or cand["topic_hint"]
            if topic not in set(settings.get("topics", [])):
                topic = cand["topic_hint"]
            hn_score = max((int(a.get("hn_score", 0)) for a in cand["articles"]), default=0)
            gdelt_domains = 0
            if settings.get("enable_gdelt_signal", False):
                gdelt_domains, last_gdelt_ts = fetch_gdelt_signal(cand["articles"][0]["title"], settings, last_gdelt_ts)

            score = compute_event_score(
                llm_eval=eval_obj,
                sources=formatted_sources,
                independent_source_count=ind_cnt,
                topic=topic,
                settings=settings,
                hn_score=hn_score,
                gdelt_domains=gdelt_domains,
                ref_now=ref_now,
            )
            cand["formatted_sources"] = formatted_sources
            cand["independent_source_count"] = ind_cnt
            cand["topic"] = topic
            cand["importance"] = max(1, min(5, int(eval_obj.get("importance", 3))))
            cand["score"] = score
            scored_candidates.append(cand)

        selected = select_events_with_quotas(scored_candidates, settings)

        # Mark non-selected articles in seen.json so we don't re-process them endlessly
        selected_ids = {c["candidate_id"] for c in selected}
        for cand in candidates_for_ranking:
            if cand["candidate_id"] not in selected_ids:
                for a in cand["articles"]:
                    seen_articles[a["url_hash"]] = {
                        "title": a["title"][:120],
                        "first_seen": now_iso,
                        "event_id": None,
                        "embedding": a.get("embedding"),
                    }

        if not selected:
            run_log["status"] = "no_change"
            run_log["llm_calls"] = tracker.calls
            run_log["models_used"] = tracker.models_used
            if not dry_run:
                write_json_atomic(seen_path, seen_doc)
                _append_run_log(logs_dir, run_log)
            return run_log

        # Step H: Selective full-text extraction
        enrich_top_events_with_fulltext(selected, settings)

        # Step I: Editorial synthesis (LLM Call #3)
        edited_map, editor_model = edit_events_digest_llm(selected, settings, tracker)

        # Step J: Code verification (numbers & entities), with max 1 correction retry
        verified_results: dict[str, dict[str, Any]] = {}
        retry_notes: dict[str, list[str]] = {}
        retry_candidates: list[dict[str, Any]] = []

        for cand in selected:
            cid = cand["candidate_id"]
            ok, errs, sanitized = verify_edited_event(edited_map.get(cid, {}), cand, settings)
            if ok and sanitized is not None:
                verified_results[cid] = sanitized
            else:
                retry_notes[cid] = errs
                retry_candidates.append(cand)

        if retry_candidates:
            retried_map, editor_model_retry = edit_events_digest_llm(
                retry_candidates,
                settings,
                tracker,
                correction_notes=retry_notes,
            )
            if editor_model_retry:
                editor_model = editor_model_retry
            for cand in retry_candidates:
                cid = cand["candidate_id"]
                ok, errs, sanitized = verify_edited_event(retried_map.get(cid, {}), cand, settings)
                if ok and sanitized is not None:
                    verified_results[cid] = sanitized
                else:
                    # Safe fallback: only show original source headline + link, never publish unverified AI prose
                    lead = cand["articles"][0]
                    verified_results[cid] = {
                        "topic": cand["topic"],
                        "headline": lead["title"][: int(settings.get("max_headline_chars", 160))],
                        "summary": "Bài viết gốc từ nguồn tin; tóm tắt AI đã bị lược bỏ do kiểm tra tự động phát hiện dữ liệu chưa khớp nguồn.",
                        "detail": None,
                        "update_note": "Nguồn tin có cập nhật mới; vui lòng xem bài gốc." if cand.get("existing_event") else None,
                        "caveats": f"Kiểm tra tự động: {'; '.join(errs)[:180]}",
                    }
                    cand["content_basis"] = "rss_description"

        # Assemble final events
        new_count = 0
        updated_count = 0
        for cand in selected:
            cid = cand["candidate_id"]
            ed = verified_results[cid]
            existing_evt = cand.get("existing_event")

            if existing_evt is not None:
                evt_id = existing_evt["id"]
                merged_sources, ind_cnt = _merge_sources(existing_evt["sources"], cand["formatted_sources"])
                updates_list = list(existing_evt.get("updates") or [])
                updates_list.insert(
                    0,
                    {
                        "at": now_iso,
                        "note": ed.get("update_note") or "Có diễn biến mới từ nguồn tin.",
                        "source_url": cand["formatted_sources"][0]["url"],
                    },
                )
                events_by_id[evt_id] = {
                    "id": evt_id,
                    "topic": ed["topic"],
                    "headline": ed["headline"],
                    "summary": ed["summary"],
                    "detail": ed["detail"] if ed["detail"] is not None else existing_evt.get("detail"),
                    "importance": cand["importance"],
                    "score": max(cand["score"], float(existing_evt.get("score", 0.0))),
                    "confidence": assign_confidence(merged_sources, ind_cnt),
                    "independent_source_count": ind_cnt,
                    "sources": merged_sources,
                    "status": "updated",
                    "first_seen_at": existing_evt["first_seen_at"],
                    "last_updated_at": now_iso,
                    "updates": updates_list[:10],
                    "content_basis": cand.get("content_basis", "rss_description"),
                    "model_used": editor_model or existing_evt.get("model_used", ""),
                    **({"caveats": ed["caveats"]} if ed.get("caveats") else {}),
                }
                updated_count += 1
            else:
                evt_id = _make_event_id(ed["headline"], now_iso)
                events_by_id[evt_id] = {
                    "id": evt_id,
                    "topic": ed["topic"],
                    "headline": ed["headline"],
                    "summary": ed["summary"],
                    "detail": ed["detail"],
                    "importance": cand["importance"],
                    "score": cand["score"],
                    "confidence": assign_confidence(cand["formatted_sources"], cand["independent_source_count"]),
                    "independent_source_count": cand["independent_source_count"],
                    "sources": cand["formatted_sources"],
                    "status": "new",
                    "first_seen_at": now_iso,
                    "last_updated_at": now_iso,
                    "updates": [],
                    "content_basis": cand.get("content_basis", "rss_description"),
                    "model_used": editor_model,
                    **({"caveats": ed["caveats"]} if ed.get("caveats") else {}),
                }
                new_count += 1

            # Update internal event centroid vector & seen cache
            vecs = [a["embedding"] for a in cand["articles"] if a.get("embedding")]
            centroid = mean_vector(vecs)
            if centroid:
                event_vectors[evt_id] = {"vector": centroid, "updated_at": now_iso}
            for a in cand["articles"]:
                seen_articles[a["url_hash"]] = {
                    "title": a["title"][:120],
                    "first_seen": now_iso,
                    "event_id": evt_id,
                    "embedding": a.get("embedding"),
                }

        final_events = sorted(events_by_id.values(), key=lambda e: float(e.get("score", 0.0)), reverse=True)
        final_payload = {
            "generated_at": now_iso,
            "last_run_status": "published",
            "events": final_events,
        }

        if not validate_events_payload(final_payload):
            raise RuntimeError("Generated events.json failed schema validation")

        # Step K: Atomic writes
        if not dry_run:
            write_json_atomic(events_path, final_payload)
            write_daily_history(history_dir, final_payload, int(settings.get("display_window_hours", 48)), ref_now=ref_now)
            write_json_atomic(seen_path, seen_doc)

        run_log["status"] = "published"
        run_log["events_new"] = new_count
        run_log["events_updated"] = updated_count
        run_log["events_unchanged"] = max(0, len(final_events) - new_count - updated_count)
        run_log["llm_calls"] = tracker.calls
        run_log["models_used"] = tracker.models_used
        run_log["errors"] = tracker.errors
        if not dry_run:
            _append_run_log(logs_dir, run_log)
        return run_log

    except Exception as exc:
        err_msg = redact_secrets(str(exc))
        run_log["status"] = "failed"
        run_log["llm_calls"] = tracker.calls
        run_log["models_used"] = tracker.models_used
        run_log["errors"] = tracker.errors + [err_msg]
        # Preserve existing good events, only update last_run_status to failed if file exists
        if not dry_run:
            if events_path.exists() and existing_events:
                failed_doc = {
                    "generated_at": existing_events_doc.get("generated_at", now_iso),
                    "last_run_status": "failed",
                    "events": existing_events,
                }
                if validate_events_payload(failed_doc):
                    write_json_atomic(events_path, failed_doc)
            _append_run_log(logs_dir, run_log)
        return run_log


def main() -> int:
    parser = argparse.ArgumentParser(description="Bảng Tin Sự Kiện - Pipeline cập nhật tin tức")
    parser.add_argument("--root", default=".", help="Thư mục gốc repository")
    parser.add_argument("--dry-run", action="store_true", help="Chạy thử không ghi file")
    args = parser.parse_args()

    result = run_pipeline(Path(args.root).resolve(), dry_run=args.dry_run)
    print(f"Pipeline status: {result['status']} | new={result['events_new']} | updated={result['events_updated']}")
    if result["status"] == "failed":
        for err in result.get("errors", []):
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
