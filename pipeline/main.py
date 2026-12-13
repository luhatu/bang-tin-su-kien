"""Main pipeline orchestrator (Steps A through K) for Bảng Tin Sự Kiện (Schema v2)."""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from typing import Any

from pipeline.cluster import (
    annotate_syndication_and_count_sources,
    build_corroboration_note,
    cluster_new_articles,
    match_clusters_to_existing_events,
    mean_vector,
)
from pipeline.collect import collect_all_sources, fetch_gdelt_signal
from pipeline.embed import attach_embeddings, probe_embedding_model
from pipeline.extract import enrich_top_events_with_fulltext
from pipeline.llm import (
    LLMUsageTracker,
    arbitrate_ambiguous_pairs,
    edit_events_digest_llm,
    probe_text_models_startup,
    rank_candidates_llm,
)
from pipeline.normalize import is_promotional_or_low_quality, normalize_url
from pipeline.rank import compute_event_score, select_also_noted, select_events_with_quotas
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
from pipeline.verify import (
    assign_confidence,
    filter_valid_event_sources,
    is_valid_article_url,
    verify_edited_event,
)


def _make_event_id(seed_text: str, now_str: str) -> str:
    date_part = now_str[:10].replace("-", "")
    digest = hashlib.sha256(f"{seed_text}|{now_str}".encode("utf-8")).hexdigest()[:6]
    return f"evt_{date_part}_{digest}"


def _merge_sources(
    existing_sources: list[dict[str, Any]],
    new_sources: list[dict[str, Any]],
    source_notes_map: dict[str, dict[str, str]] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    by_url: dict[str, dict[str, Any]] = {}
    for s in existing_sources:
        by_url[s["url"]] = dict(s)
    for s in new_sources:
        copy_s = dict(s)
        if source_notes_map:
            note = source_notes_map.get(normalize_url(copy_s["url"]))
            if note:
                if note.get("angle"):
                    copy_s["angle"] = note["angle"]
                if note.get("snippet"):
                    copy_s["snippet"] = note["snippet"]
        if s["url"] not in by_url:
            copy_s["role"] = "supporting"
            by_url[s["url"]] = copy_s
        else:
            if copy_s.get("angle"):
                by_url[s["url"]]["angle"] = copy_s["angle"]
            if copy_s.get("snippet"):
                by_url[s["url"]]["snippet"] = copy_s["snippet"]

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
    """Append compact run summary to recent_runs (up to 20 entries) without overwriting past runs."""
    log_path = logs_dir / "latest-run.json"
    prev = read_json_safe(log_path, {})
    history = prev.get("recent_runs", []) if isinstance(prev, dict) else []
    if not isinstance(history, list):
        history = []

    compact = {
        "ran_at": run_record["ran_at"],
        "status": run_record["status"],
        "sources_succeeded": run_record["sources"].get("succeeded", 0),
        "sources_failed": run_record["sources"].get("failed", 0),
        "collected_count": run_record["collected_count"],
        "new_articles_count": run_record["new_articles_count"],
        "events_new": run_record["events_new"],
        "events_updated": run_record["events_updated"],
        "also_noted_count": run_record["also_noted_count"],
        "llm_calls": run_record["llm_calls"],
        "models_used": run_record["models_used"],
    }
    history = [compact] + history[:19]
    payload = dict(run_record)
    payload["recent_runs"] = history
    write_json_atomic(log_path, payload)


def run_pipeline(
    root_dir: Path,
    dry_run: bool = False,
    text_probe_fn: Any = None,
    embed_probe_fn: Any = None,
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
        {
            "schema_version": 2,
            "generated_at": None,
            "last_run_status": "not_run",
            "is_sample": False,
            "events": [],
            "also_noted": [],
        },
    )
    existing_events = prune_events(existing_events_doc.get("events", []), retention_days, ref_now=ref_now)

    seen_doc = read_json_safe(seen_path, {"updated_at": now_iso, "articles": {}, "event_vectors": {}})
    seen_doc = prune_seen_cache(seen_doc, retention_days, ref_now=ref_now)
    seen_articles: dict[str, Any] = seen_doc["articles"]
    event_vectors: dict[str, Any] = seen_doc["event_vectors"]
    is_first_run = len(seen_articles) == 0

    run_log: dict[str, Any] = {
        "schema_version": int(settings.get("schema_version", 2)),
        "pipeline_version": str(settings.get("pipeline_version", "2.1.0")),
        "ran_at": now_iso,
        "status": "failed",
        "sources": {"succeeded": 0, "failed": 0, "skipped": 0, "failures": [], "notes": []},
        "collected_count": 0,
        "new_articles_count": 0,
        "filtered_articles_count": 0,
        "clusters_count": 0,
        "ambiguous_pairs_count": 0,
        "events_new": 0,
        "events_updated": 0,
        "events_unchanged": len(existing_events),
        "also_noted_count": 0,
        "clustering_quality": None,
        "models_used": [],
        "llm_calls": {"gemini": 0, "openrouter": 0},
        "errors": [],
    }

    # Step A: Collect from RSS, Guardian, Hacker News
    collected, source_stats = collect_all_sources(sources_cfg, settings, is_first_run=is_first_run)
    run_log["sources"] = source_stats
    run_log["collected_count"] = len(collected)

    # Track exact article-level URLs collected during this run (for P0.3 verification)
    collected_urls: set[str] = set()
    for art in collected:
        if is_valid_article_url(art.get("url")):
            collected_urls.add(art["url"])
            collected_urls.add(normalize_url(art["url"]))

    # Step B: Exact URL deduplication against seen.json and within batch
    seen_in_batch: set[str] = set()
    unseen_articles: list[dict[str, Any]] = []
    for art in collected:
        if not is_valid_article_url(art.get("url")):
            continue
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

    # P2.2 Startup probe: verify configured text & embedding models before heavy processing
    startup_warnings: list[str] = []
    provider_kind, active_text_model, text_warns = probe_text_models_startup(settings, probe_fn=text_probe_fn)
    startup_warnings.extend(text_warns)

    if provider_kind is None or active_text_model is None:
        run_log["status"] = "failed"
        run_log["errors"] = startup_warnings + ["Startup check failed: no usable text generation model available; events.json preserved."]
        if not dry_run:
            _append_run_log(logs_dir, run_log)
        return run_log

    active_embed_model, embed_warns = probe_embedding_model(settings, probe_fn=embed_probe_fn)
    startup_warnings.extend(embed_warns)

    # Step D: Multilingual Embedding (or degraded lexical fallback if embedding probe failed)
    if active_embed_model:
        clustering_quality = attach_embeddings(
            filtered_articles,
            seen_articles,
            settings,
            model_override=active_embed_model,
        )
        if active_embed_model not in run_log["models_used"] and clustering_quality == "semantic":
            run_log["models_used"].append(active_embed_model)
    else:
        for art in filtered_articles:
            art["embedding"] = None
        clustering_quality = "degraded"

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
    prefer_openrouter = provider_kind == "openrouter"
    if provider_kind == "gemini":
        tracker.active_gemini_text_model = active_text_model

    try:
        # Optional LLM Call #1: Arbitrate ambiguous pairs
        arbitration = (
            arbitrate_ambiguous_pairs(ambiguous_pairs, settings, tracker, prefer_openrouter=prefer_openrouter)
            if ambiguous_pairs
            else {}
        )

        events_by_id: dict[str, dict[str, Any]] = {
            e["id"]: dict(e, status="unchanged") for e in existing_events
        }

        candidates_for_ranking: list[dict[str, Any]] = []
        repost_attached_count = 0

        def _attach_repost(cl: dict[str, Any], evt_id: str) -> None:
            nonlocal repost_attached_count
            evt = events_by_id[evt_id]
            new_sources, _ = annotate_syndication_and_count_sources(cl["articles"])
            valid_new, _ = filter_valid_event_sources(new_sources, collected_urls=collected_urls)
            if not valid_new:
                return
            merged_sources, ind_cnt = _merge_sources(evt["sources"], valid_new)
            evt["sources"] = merged_sources
            evt["independent_source_count"] = ind_cnt
            evt["confidence"] = assign_confidence(merged_sources, ind_cnt)
            corr = build_corroboration_note(merged_sources, ind_cnt)
            if corr:
                evt["corroboration_note"] = corr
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

        if not candidates_for_ranking:
            final_events = sorted(events_by_id.values(), key=lambda e: float(e.get("score", 0.0)), reverse=True)
            payload = {
                "schema_version": 2,
                "generated_at": now_iso,
                "last_run_status": "published" if repost_attached_count > 0 else "no_change",
                "is_sample": False,
                "events": final_events,
                "also_noted": existing_events_doc.get("also_noted", []),
            }
            if not dry_run and validate_events_payload(payload):
                write_json_atomic(events_path, payload)
                write_daily_history(history_dir, payload, int(settings.get("display_window_hours", 48)), ref_now=ref_now)
                write_json_atomic(seen_path, seen_doc)
            run_log["status"] = payload["last_run_status"]
            run_log["llm_calls"] = tracker.calls
            for m in tracker.models_used:
                if m not in run_log["models_used"]:
                    run_log["models_used"].append(m)
            run_log["errors"] = startup_warnings + tracker.errors
            if not dry_run:
                _append_run_log(logs_dir, run_log)
            return run_log

        # Step F & G: LLM Call #2 (Ranking)
        max_rank = int(settings.get("max_clusters_for_ranking", 25))
        candidates_for_ranking.sort(key=lambda c: len(c["articles"]), reverse=True)
        rank_pool = candidates_for_ranking[:max_rank]

        llm_rankings = rank_candidates_llm(rank_pool, settings, tracker, prefer_openrouter=prefer_openrouter)

        last_gdelt_ts = 0.0
        scored_candidates: list[dict[str, Any]] = []
        for cand in rank_pool:
            formatted_sources, ind_cnt = annotate_syndication_and_count_sources(cand["articles"])
            valid_sources, ind_cnt = filter_valid_event_sources(formatted_sources, collected_urls=collected_urls)
            if not valid_sources:
                continue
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
                sources=valid_sources,
                independent_source_count=ind_cnt,
                topic=topic,
                settings=settings,
                hn_score=hn_score,
                gdelt_domains=gdelt_domains,
                ref_now=ref_now,
            )
            cand["formatted_sources"] = valid_sources
            cand["independent_source_count"] = ind_cnt
            cand["topic"] = topic
            cand["importance"] = max(1, min(5, int(eval_obj.get("importance", 3))))
            cand["score"] = score
            scored_candidates.append(cand)

        selected = select_events_with_quotas(scored_candidates, settings)
        also_noted_raw = select_also_noted(scored_candidates, selected, settings)
        also_noted = [
            item
            for item in also_noted_raw
            if is_valid_article_url(item.get("url"), collected_urls=collected_urls)
        ]

        # Mark non-selected articles in seen.json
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

        if not selected and not also_noted:
            run_log["status"] = "no_change"
            run_log["llm_calls"] = tracker.calls
            for m in tracker.models_used:
                if m not in run_log["models_used"]:
                    run_log["models_used"].append(m)
            run_log["errors"] = startup_warnings + tracker.errors
            if not dry_run:
                write_json_atomic(seen_path, seen_doc)
                _append_run_log(logs_dir, run_log)
            return run_log

        # Step H: Selective full-text extraction
        enrich_top_events_with_fulltext(selected, settings)

        # Step I: Editorial synthesis (LLM Call #3, strictly <= 3 total calls)
        edited_map, editor_model = (
            edit_events_digest_llm(selected, settings, tracker, prefer_openrouter=prefer_openrouter)
            if selected
            else ({}, "")
        )

        # Step J: Code verification without adding a 4th LLM call
        verified_results: dict[str, dict[str, Any]] = {}
        for cand in selected:
            cid = cand["candidate_id"]
            ok, errs, sanitized = verify_edited_event(edited_map.get(cid, {}), cand, settings)
            if ok and sanitized is not None:
                verified_results[cid] = sanitized
            else:
                lead = cand["articles"][0]
                verified_results[cid] = {
                    "topic": cand["topic"],
                    "headline": lead["title"][: int(settings.get("max_headline_chars", 160))],
                    "summary": "Bài viết gốc từ nguồn tin; tóm tắt AI đã được lược bỏ do kiểm tra tự động phát hiện dữ liệu chưa khớp nguồn.",
                    "detail": None,
                    "background": None,
                    "what_to_watch": None,
                    "key_facts": None,
                    "corroboration_note": None,
                    "source_notes_map": {},
                    "update_note": "Nguồn tin có cập nhật mới; vui lòng xem bài gốc." if cand.get("existing_event") else None,
                    "caveats": f"Kiểm tra tự động: {'; '.join(errs)[:180]}",
                }
                cand["content_basis"] = "rss_description"

        # Assemble final events (schema v2)
        new_count = 0
        updated_count = 0
        for cand in selected:
            cid = cand["candidate_id"]
            ed = verified_results[cid]
            existing_evt = cand.get("existing_event")
            source_notes_map = ed.get("source_notes_map") or {}

            # Attach per-source angle & snippet to formatted_sources
            enriched_sources: list[dict[str, Any]] = []
            for s in cand["formatted_sources"]:
                cs = dict(s)
                note = source_notes_map.get(normalize_url(cs["url"]))
                if note:
                    if note.get("angle"):
                        cs["angle"] = note["angle"]
                    if note.get("snippet"):
                        cs["snippet"] = note["snippet"]
                enriched_sources.append(cs)

            if existing_evt is not None:
                evt_id = existing_evt["id"]
                merged_sources, ind_cnt = _merge_sources(existing_evt["sources"], enriched_sources, source_notes_map)
                valid_sources, ind_cnt = filter_valid_event_sources(merged_sources)
                if not valid_sources:
                    continue
                updates_list = list(existing_evt.get("updates") or [])
                updates_list.insert(
                    0,
                    {
                        "at": now_iso,
                        "note": ed.get("update_note") or "Có diễn biến mới từ nguồn tin.",
                        "source_url": valid_sources[0]["url"],
                    },
                )
                corr_note = ed.get("corroboration_note") or build_corroboration_note(valid_sources, ind_cnt)
                events_by_id[evt_id] = {
                    "id": evt_id,
                    "topic": ed["topic"],
                    "headline": ed["headline"],
                    "summary": ed["summary"],
                    "detail": ed["detail"] if ed["detail"] is not None else existing_evt.get("detail"),
                    "background": ed.get("background") or existing_evt.get("background"),
                    "what_to_watch": ed.get("what_to_watch") or existing_evt.get("what_to_watch"),
                    "key_facts": ed.get("key_facts") or existing_evt.get("key_facts"),
                    "importance": cand["importance"],
                    "score": max(cand["score"], float(existing_evt.get("score", 0.0))),
                    "confidence": assign_confidence(valid_sources, ind_cnt),
                    "independent_source_count": ind_cnt,
                    "corroboration_note": corr_note,
                    "sources": valid_sources,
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
                valid_sources, ind_cnt = filter_valid_event_sources(enriched_sources, collected_urls=collected_urls)
                if not valid_sources:
                    continue
                evt_id = _make_event_id(ed["headline"], now_iso)
                corr_note = ed.get("corroboration_note") or build_corroboration_note(valid_sources, ind_cnt)
                events_by_id[evt_id] = {
                    "id": evt_id,
                    "topic": ed["topic"],
                    "headline": ed["headline"],
                    "summary": ed["summary"],
                    "detail": ed["detail"],
                    "background": ed.get("background"),
                    "what_to_watch": ed.get("what_to_watch"),
                    "key_facts": ed.get("key_facts"),
                    "importance": cand["importance"],
                    "score": cand["score"],
                    "confidence": assign_confidence(valid_sources, ind_cnt),
                    "independent_source_count": ind_cnt,
                    "corroboration_note": corr_note,
                    "sources": valid_sources,
                    "status": "new",
                    "first_seen_at": now_iso,
                    "last_updated_at": now_iso,
                    "updates": [],
                    "content_basis": cand.get("content_basis", "rss_description"),
                    "model_used": editor_model,
                    **({"caveats": ed["caveats"]} if ed.get("caveats") else {}),
                }
                new_count += 1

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
            "schema_version": 2,
            "generated_at": now_iso,
            "last_run_status": "published",
            "is_sample": False,
            "events": final_events,
            "also_noted": also_noted,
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
        run_log["also_noted_count"] = len(also_noted)
        run_log["llm_calls"] = tracker.calls
        for m in tracker.models_used:
            if m not in run_log["models_used"]:
                run_log["models_used"].append(m)
        run_log["errors"] = startup_warnings + tracker.errors
        if not dry_run:
            _append_run_log(logs_dir, run_log)
        return run_log

    except Exception as exc:
        err_msg = redact_secrets(str(exc))
        run_log["status"] = "failed"
        run_log["llm_calls"] = tracker.calls
        for m in tracker.models_used:
            if m not in run_log["models_used"]:
                run_log["models_used"].append(m)
        run_log["errors"] = startup_warnings + tracker.errors + [err_msg]
        # Never overwrite events.json on pipeline failure; preserve existing data intact
        if not dry_run:
            _append_run_log(logs_dir, run_log)
        return run_log


def main() -> int:
    parser = argparse.ArgumentParser(description="Bảng Tin Sự Kiện - Pipeline cập nhật tin tức")
    parser.add_argument("--root", default=".", help="Thư mục gốc repository")
    parser.add_argument("--dry-run", action="store_true", help="Chạy thử không ghi file")
    args = parser.parse_args()

    result = run_pipeline(Path(args.root).resolve(), dry_run=args.dry_run)
    print(
        f"Pipeline status: {result['status']} | new={result['events_new']} | "
        f"updated={result['events_updated']} | also_noted={result['also_noted_count']}"
    )
    if result["status"] == "failed":
        for err in result.get("errors", []):
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
