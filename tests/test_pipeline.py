"""Automated test suite (compatible with both pytest and python -m unittest)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from pipeline.cluster import (
    annotate_syndication_and_count_sources,
    build_corroboration_note,
    cluster_new_articles,
    match_clusters_to_existing_events,
)
from pipeline.embed import attach_embeddings, probe_embedding_model
from pipeline.llm import (
    LLMUsageTracker,
    call_llm_with_fallback,
    extract_json_payload,
    probe_text_models_startup,
)
from pipeline.main import _append_run_log, run_pipeline
from pipeline.normalize import (
    is_promotional_or_low_quality,
    normalize_url,
    parse_datetime,
    url_hash,
)
from pipeline.rank import compute_event_score, select_also_noted, select_events_with_quotas
from pipeline.store import (
    format_iso_vn,
    now_vn,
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
from tools.make_zip import build_release_zip, collect_package_files

ROOT_DIR = Path(__file__).resolve().parent.parent


class TestPipelineCore(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = read_json_safe(ROOT_DIR / "config" / "settings.json", {})

    def test_initial_live_state_and_sample_isolation(self) -> None:
        live_events = read_json_safe(ROOT_DIR / "data" / "events.json", {})
        self.assertEqual(live_events.get("schema_version"), 2)
        self.assertIsNone(live_events.get("generated_at"))
        self.assertEqual(live_events.get("last_run_status"), "not_run")
        self.assertFalse(live_events.get("is_sample"))
        self.assertEqual(live_events.get("events"), [])
        self.assertEqual(live_events.get("also_noted"), [])
        self.assertTrue(validate_events_payload(live_events))

        sample_events = read_json_safe(ROOT_DIR / "data" / "sample" / "events.sample.json", {})
        self.assertTrue(sample_events.get("is_sample"))
        self.assertTrue(validate_events_payload(sample_events))
        self.assertGreater(len(sample_events.get("events", [])), 0)

        live_log = read_json_safe(ROOT_DIR / "logs" / "latest-run.json", {})
        self.assertEqual(live_log.get("status"), "not_run")
        self.assertEqual(live_log.get("schema_version"), 2)
        self.assertEqual(live_log.get("sources", {}).get("succeeded"), 0)
        self.assertEqual(live_log.get("collected_count"), 0)
        self.assertEqual(live_log.get("llm_calls"), {"gemini": 0, "openrouter": 0})
        self.assertEqual(live_log.get("recent_runs"), [])

    def test_recent_runs_append_and_cap_at_20(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp) / "logs"
            logs_dir.mkdir(parents=True)
            for idx in range(25):
                rec = {
                    "schema_version": 2,
                    "pipeline_version": "2.1.0",
                    "ran_at": f"2026-12-13T{idx:02d}:00:00+07:00" if idx < 24 else "2026-12-14T00:00:00+07:00",
                    "status": "no_change" if idx % 2 == 0 else "published",
                    "sources": {"succeeded": idx, "failed": 0, "skipped": 0, "failures": [], "notes": []},
                    "collected_count": idx * 2,
                    "new_articles_count": idx,
                    "events_new": 1 if idx % 2 else 0,
                    "events_updated": 0,
                    "also_noted_count": 0,
                    "llm_calls": {"gemini": 0, "openrouter": 0},
                    "models_used": [],
                }
                _append_run_log(logs_dir, rec)
            saved = read_json_safe(logs_dir / "latest-run.json", {})
            recent = saved.get("recent_runs", [])
            self.assertEqual(len(recent), 20)
            self.assertEqual(recent[0]["ran_at"], "2026-12-14T00:00:00+07:00")
            self.assertEqual(recent[-1]["sources_succeeded"], 5)

    def test_url_normalization_and_dedup(self) -> None:
        u1 = "HTTPS://VnExpress.net/tin-tuc/thoi-su/?utm_source=fb&fbclid=abc123&b=2&a=1#section"
        u2 = "https://vnexpress.net/tin-tuc/thoi-su?a=1&b=2"
        self.assertEqual(normalize_url(u1), u2)
        self.assertEqual(url_hash(u1), url_hash(u2))
        self.assertEqual(normalize_url("javascript:alert(1)"), "")

    def test_article_level_https_url_validation(self) -> None:
        collected = {
            "https://www.nature.com/articles/d41586-026-0001-1",
            "https://www.who.int/news/item/13-12-2026-flu-update",
        }
        # Reject homepage/root URLs, http://, and uncollected URLs
        self.assertFalse(is_valid_article_url("https://www.nature.com"))
        self.assertFalse(is_valid_article_url("https://www.who.int/"))
        self.assertFalse(is_valid_article_url("http://www.nature.com/articles/d41586-026-0001-1"))
        self.assertFalse(is_valid_article_url("javascript:alert(1)"))
        self.assertFalse(
            is_valid_article_url("https://www.bbc.com/news/not-in-this-run", collected_urls=collected)
        )
        self.assertTrue(
            is_valid_article_url("https://www.nature.com/articles/d41586-026-0001-1", collected_urls=collected)
        )

        sources = [
            {"name": "Homepage Bad", "url": "https://www.who.int/", "tier": "primary", "role": "primary"},
            {
                "name": "Nature",
                "url": "https://www.nature.com/articles/d41586-026-0001-1",
                "tier": "primary",
                "role": "supporting",
            },
            {
                "name": "Uncollected",
                "url": "https://arstechnica.com/science/2026/12/fake-invented-url/",
                "tier": "quality",
                "role": "supporting",
            },
        ]
        valid, ind_cnt = filter_valid_event_sources(sources, collected_urls=collected)
        self.assertEqual(len(valid), 1)
        self.assertEqual(valid[0]["name"], "Nature")
        self.assertEqual(valid[0]["role"], "primary")
        self.assertEqual(ind_cnt, 1)

        # If all sources invalid, returns empty list so event is dropped
        only_bad, ind_zero = filter_valid_event_sources(
            [{"name": "Root", "url": "https://www.nature.com", "tier": "primary", "role": "primary"}],
            collected_urls=collected,
        )
        self.assertEqual(only_bad, [])
        self.assertEqual(ind_zero, 0)

    def test_prefilter_promo(self) -> None:
        self.assertTrue(is_promotional_or_low_quality("[QC] Giảm giá sốc 50% mua ngay", "Mã giảm giá", "https://example.com/ad"))
        self.assertTrue(is_promotional_or_low_quality("Ngắn", "Tóm tắt", "https://example.com/short"))
        self.assertFalse(
            is_promotional_or_low_quality(
                "WHO cảnh báo nguy cơ bùng phát cúm mùa chủng mới tại châu Á",
                "Cơ quan y tế kêu gọi tăng cường giám sát dịch tễ.",
                "https://www.who.int/news/item/123",
            )
        )

    def test_clustering_cross_lingual_and_time_window(self) -> None:
        now = now_vn()
        art_vi = {
            "url": "https://vnexpress.net/a-1",
            "url_hash": "h1",
            "title": "WHO cảnh báo cúm mùa tại Tây Thái Bình Dương",
            "summary": "Tăng cường tiêm phòng.",
            "published_at": format_iso_vn(now),
            "tier": "quality",
            "source_name": "VnExpress",
            "embedding": [0.9, 0.4, 0.1],
        }
        art_en = {
            "url": "https://www.who.int/news/b-1",
            "url_hash": "h2",
            "title": "WHO urges flu surveillance in Western Pacific",
            "summary": "Expand vaccination.",
            "published_at": format_iso_vn(now - timedelta(hours=2)),
            "tier": "primary",
            "source_name": "WHO News",
            "embedding": [0.89, 0.42, 0.11],
        }
        art_diff = {
            "url": "https://bbc.com/news/c-1",
            "url_hash": "h3",
            "title": "New battery breakthrough in Nature",
            "summary": "Solid state cell.",
            "published_at": format_iso_vn(now - timedelta(hours=1)),
            "tier": "quality",
            "source_name": "BBC",
            "embedding": [0.05, 0.1, 0.99],
        }
        art_old = {
            "url": "https://tuoitre.vn/d-1",
            "url_hash": "h4",
            "title": "WHO cảnh báo cúm mùa tháng trước",
            "summary": "Tin cũ.",
            "published_at": format_iso_vn(now - timedelta(hours=96)),
            "tier": "quality",
            "source_name": "Tuổi Trẻ",
            "embedding": [0.9, 0.4, 0.1],
        }

        clusters = cluster_new_articles([art_vi, art_en, art_diff, art_old], self.settings, "semantic")
        self.assertEqual(len(clusters), 3)
        sizes = sorted(len(c["articles"]) for c in clusters)
        self.assertEqual(sizes, [1, 1, 2])

    def test_match_existing_repost_vs_new_development(self) -> None:
        now = now_vn()
        existing = [
            {
                "id": "evt_1",
                "topic": "Sức khỏe cộng đồng",
                "headline": "WHO khuyến nghị tăng cường giám sát cúm mùa tại Tây Thái Bình Dương",
                "summary": "Tổ chức Y tế Thế giới đề nghị mở rộng xét nghiệm và tiêm phòng.",
                "last_updated_at": format_iso_vn(now - timedelta(hours=8)),
                "first_seen_at": format_iso_vn(now - timedelta(hours=12)),
                "sources": [{"name": "WHO News", "url": "https://www.who.int/news/item/1", "tier": "primary", "role": "primary", "syndicated_from": None}],
                "score": 80.0,
            }
        ]
        event_vectors = {"evt_1": {"vector": [0.9, 0.4, 0.1], "updated_at": format_iso_vn(now - timedelta(hours=8))}}

        repost_cluster = {
            "cluster_id": "clu_1",
            "centroid": [0.9, 0.4, 0.1],
            "articles": [
                {
                    "url": "https://bbc.com/news/flu-repost",
                    "url_hash": "r1",
                    "title": "WHO khuyến nghị tăng cường giám sát cúm mùa tại Tây Thái Bình Dương",
                    "summary": "Tổ chức Y tế Thế giới đề nghị mở rộng xét nghiệm và tiêm phòng.",
                    "published_at": format_iso_vn(now - timedelta(hours=7)),
                    "tier": "quality",
                    "source_name": "BBC",
                }
            ],
        }
        res_repost = match_clusters_to_existing_events([repost_cluster], existing, event_vectors, self.settings)
        self.assertEqual(len(res_repost["direct_matches"]), 1)
        self.assertFalse(res_repost["direct_matches"][0]["has_new_development"])

        update_cluster = {
            "cluster_id": "clu_2",
            "centroid": [0.89, 0.41, 0.12],
            "articles": [
                {
                    "url": "https://www.who.int/news/item/update-2",
                    "url_hash": "u2",
                    "title": "Ba quốc gia ghi nhận thêm biến thể mới và kích hoạt kho thuốc dự phòng",
                    "summary": "Bộ Y tế các nước công bố số liệu giải trình tự gene mới nhất trong tuần.",
                    "published_at": format_iso_vn(now),
                    "tier": "primary",
                    "source_name": "WHO News",
                }
            ],
        }
        res_upd = match_clusters_to_existing_events([update_cluster], existing, event_vectors, self.settings)
        self.assertEqual(len(res_upd["direct_matches"]), 1)
        self.assertTrue(res_upd["direct_matches"][0]["has_new_development"])

    def test_syndication_confidence_and_corroboration_note(self) -> None:
        articles = [
            {
                "url": "https://www.nature.com/articles/s1",
                "title": "New solid state electrolyte reaches 40% higher energy density",
                "summary": "Researchers in Tokyo report ceramic battery results.",
                "tier": "primary",
                "source_name": "Nature",
                "published_at": "2026-12-13T09:00:00+07:00",
            },
            {
                "url": "https://arstechnica.com/science/2026/12/solid-state-cell",
                "title": "Ceramic solid-state design cuts heat risk while cost questions remain",
                "summary": "Independent battery engineers caution scale-up takes three to five years.",
                "tier": "quality",
                "source_name": "Ars Technica",
                "published_at": "2026-12-13T10:00:00+07:00",
            },
            {
                "url": "https://vnexpress.net/pin-moi-40-phan-tram-1.html",
                "title": "Pin mới đạt mật độ năng lượng cao hơn 40%",
                "summary": "Theo Nature, nhóm nghiên cứu Nhật Bản vừa công bố mẫu pin điện phân gốm.",
                "tier": "quality",
                "source_name": "VnExpress Khoa học",
                "published_at": "2026-12-13T11:00:00+07:00",
            },
            {
                "url": "https://news.ycombinator.com/item?id=999",
                "title": "Show HN discussion on battery study",
                "summary": "Community thread",
                "tier": "community",
                "source_name": "Hacker News",
                "published_at": "2026-12-13T11:30:00+07:00",
            },
        ]
        sources, ind_count = annotate_syndication_and_count_sources(articles)
        # Nature + Ars Technica are 2 truly independent sources; VnExpress cited Nature; HN excluded
        self.assertEqual(ind_count, 2)
        self.assertEqual(assign_confidence(sources, ind_count), "primary_source")
        vn_src = next(s for s in sources if s["name"] == "VnExpress Khoa học")
        self.assertEqual(vn_src["syndicated_from"], "Nature")

        corr_note = build_corroboration_note(sources, ind_count)
        self.assertIsNotNone(corr_note)
        self.assertIn("VnExpress Khoa học dẫn lại từ Nature", corr_note)
        self.assertIn("Ars Technica", corr_note)

        # Non-primary single source vs multi_source check
        non_primary_single = [{"name": "BBC", "url": "https://bbc.com/news/1", "tier": "quality", "syndicated_from": None}]
        self.assertEqual(assign_confidence(non_primary_single, 1), "single_source")
        non_primary_multi = [
            {"name": "BBC", "url": "https://bbc.com/news/1", "tier": "quality", "syndicated_from": None},
            {"name": "CNBC", "url": "https://cnbc.com/2026/1", "tier": "quality", "syndicated_from": None},
        ]
        self.assertEqual(assign_confidence(non_primary_multi, 2), "multi_source")

    def test_scoring_quotas_and_also_noted(self) -> None:
        now = now_vn()
        sources = [
            {"name": "WHO News", "url": "https://www.who.int/news/item/1", "tier": "primary", "published_at": format_iso_vn(now)},
            {"name": "BBC", "url": "https://bbc.com/news/1", "tier": "quality", "published_at": format_iso_vn(now)},
        ]
        score = compute_event_score(
            {"importance": 5, "freshness": 4, "impact": 4, "is_promotional": False},
            sources,
            independent_source_count=2,
            topic="Sức khỏe cộng đồng",
            settings=self.settings,
            ref_now=now,
        )
        self.assertGreaterEqual(score, 80.0)

        cands = [
            {
                "candidate_id": "1",
                "topic": "Công nghệ & AI",
                "score": 90,
                "formatted_sources": [{"name": "The Verge", "url": "https://theverge.com/2026/a", "role": "primary", "published_at": format_iso_vn(now)}],
                "articles": [{"title": "Sự kiện công nghệ 1", "source_name": "The Verge"}],
            },
            {
                "candidate_id": "2",
                "topic": "Công nghệ & AI",
                "score": 85,
                "formatted_sources": [{"name": "Ars", "url": "https://arstechnica.com/2026/b", "role": "primary", "published_at": format_iso_vn(now)}],
                "articles": [{"title": "Sự kiện công nghệ 2", "source_name": "Ars"}],
            },
            {
                "candidate_id": "3",
                "topic": "Công nghệ & AI",
                "score": 82,
                "formatted_sources": [{"name": "TechCrunch", "url": "https://techcrunch.com/2026/c", "role": "primary", "published_at": format_iso_vn(now)}],
                "articles": [{"title": "Sự kiện tràn hạn mức chủ đề", "source_name": "TechCrunch"}],
            },
            {
                "candidate_id": "4",
                "topic": "Khoa học",
                "score": 70,
                "formatted_sources": [{"name": "Nature", "url": "https://nature.com/articles/d", "role": "primary", "published_at": format_iso_vn(now)}],
                "articles": [{"title": "Sự kiện khoa học", "source_name": "Nature"}],
            },
            {
                "candidate_id": "5",
                "topic": "Khoa học",
                "score": 45,
                "formatted_sources": [{"name": "Science", "url": "https://science.org/doi/e", "role": "primary", "published_at": format_iso_vn(now)}],
                "articles": [{"title": "Điểm thấp bị loại", "source_name": "Science"}],
            },
        ]
        selected = select_events_with_quotas(cands, self.settings)
        self.assertEqual([c["candidate_id"] for c in selected], ["1", "2", "4"])

        also = select_also_noted(cands, selected, self.settings)
        self.assertEqual(len(also), 1)
        self.assertEqual(also[0]["headline"], "Sự kiện tràn hạn mức chủ đề")
        self.assertEqual(also[0]["url"], "https://techcrunch.com/2026/c")

    def test_verify_schema_v2_and_per_source_key_facts(self) -> None:
        cand = {
            "candidate_id": "c1",
            "topic": "Khoa học",
            "content_basis": "full_article",
            "extracted_source_url": "https://www.nature.com/articles/battery-1",
            "articles": [
                {
                    "url": "https://www.nature.com/articles/battery-1",
                    "source_name": "Nature",
                    "title": "Pin thể rắn mới đạt mật độ cao hơn 40%",
                    "summary": "Thử nghiệm ghi nhận pin giữ 85% dung lượng sau 1.000 chu kỳ.",
                },
                {
                    "url": "https://arstechnica.com/science/2026/battery-cost/",
                    "source_name": "Ars Technica",
                    "title": "Chi phí sản xuất pin vẫn là rào cản",
                    "summary": "Chuyên gia đánh giá cần thêm 3 năm để kiểm chứng quy mô nhà máy.",
                },
            ],
            "extracted_text": "Nhóm nghiên cứu tại Tokyo công bố thử nghiệm với 1.000 chu kỳ sạc và mức tăng 40%.",
        }
        ai_out = {
            "topic": "Khoa học",
            "headline": "Pin thể rắn mới tăng 40% mật độ năng lượng",
            "summary": "Nghiên cứu trên tạp chí Nature ghi nhận pin duy trì 85% dung lượng sau 1.000 chu kỳ sạc.",
            "detail": {
                "summary": "Nhóm nghiên cứu tại Tokyo công bố thiết kế pin mới trên Nature với mức tăng 40% mật độ và giữ 85% dung lượng sau 1.000 chu kỳ.",
                "key_points": ["Tăng 40% mật độ", "Giữ 85% dung lượng", "Thử nghiệm 1.000 chu kỳ"],
                "why_it_matters": "Cải thiện an toàn và quãng đường xe điện.",
            },
            "background": "Pin dung môi lỏng dễ nhạy cảm với nhiệt độ cao.",
            "what_to_watch": "Theo dõi lộ trình mở rộng nhà máy trong 3 năm tới.",
            "key_facts": [
                {
                    "label": "Mật độ năng lượng",
                    "value": "Tăng 40%",
                    "source_url": "https://www.nature.com/articles/battery-1",
                },
                {
                    "label": "Số bịa không có trong bài này",
                    "value": "Giảm 99% chi phí",
                    "source_url": "https://arstechnica.com/science/2026/battery-cost/",
                },
            ],
            "corroboration_note": "Nature công bố dữ liệu gốc; Ars Technica phân tích riêng về chi phí.",
            "source_notes": [
                {
                    "url": "https://www.nature.com/articles/battery-1",
                    "angle": "Công bố thông số thử nghiệm chu kỳ sạc.",
                    "snippet": " ".join(["từ"] * 35),  # > 25 words must be truncated
                }
            ],
        }
        ok, errs, sanitized = verify_edited_event(ai_out, cand, self.settings)
        self.assertTrue(ok, msg=f"Unexpected errors: {errs}")
        self.assertIsNotNone(sanitized)
        # Only the bad key_fact (99%) is dropped; valid 40% key_fact survives and whole event is preserved
        self.assertEqual(len(sanitized["key_facts"]), 1)
        self.assertEqual(sanitized["key_facts"][0]["label"], "Mật độ năng lượng")
        # Snippet truncated to <= 25 words
        snip = sanitized["source_notes_map"]["https://www.nature.com/articles/battery-1"]["snippet"]
        self.assertLessEqual(len(snip.split()), 25)

        # Hallucinated number in core summary still rejects whole AI draft
        bad_ai = dict(ai_out, summary="Nghiên cứu giúp SpaceX tăng hiệu suất 99% trong năm 2035.")
        ok_bad, errs_bad, _ = verify_edited_event(bad_ai, cand, self.settings)
        self.assertFalse(ok_bad)
        self.assertTrue(any("unverified numbers" in e for e in errs_bad))

        # RSS description must never carry detail or schema v2 detail extras
        cand_rss = dict(cand, content_basis="rss_description")
        ok_rss, _, sanitized_rss = verify_edited_event(ai_out, cand_rss, self.settings)
        self.assertTrue(ok_rss)
        self.assertIsNone(sanitized_rss["detail"])
        self.assertIsNone(sanitized_rss["key_facts"])

    def test_llm_fallback_quota_and_startup_probes(self) -> None:
        tracker = LLMUsageTracker(self.settings)
        tracker.consume_logical_slot("step_1")
        tracker.consume_logical_slot("step_2")
        tracker.consume_logical_slot("step_3")
        with self.assertRaises(RuntimeError):
            tracker.consume_logical_slot("step_4_forbidden")

        def fail_gemini(*args, **kwargs):
            tracker.calls["gemini"] += 1
            raise RuntimeError("429 RESOURCE_EXHAUSTED")

        def ok_openrouter(*args, **kwargs):
            tracker.calls["openrouter"] += 1
            return {"ok": True}, "openrouter/free"

        res, model = call_llm_with_fallback(
            "hi", "sys", self.settings, tracker, gemini_fn=fail_gemini, openrouter_fn=ok_openrouter
        )
        self.assertEqual(res, {"ok": True})
        self.assertEqual(model, "openrouter/free")

        # Startup probe falls back from text_primary -> text_gemini_fallback
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_key", "OPENROUTER_API_KEY": ""}, clear=False):
            def mock_probe(provider: str, candidate: str) -> None:
                if candidate == self.settings["models"]["text_primary"]:
                    raise RuntimeError("404 model deprecated")

            prov, selected_model, warns = probe_text_models_startup(self.settings, probe_fn=mock_probe)
            self.assertEqual(prov, "gemini")
            self.assertEqual(selected_model, self.settings["models"]["text_gemini_fallback"])
            self.assertTrue(any("switched to Gemini fallback" in w for w in warns))

        # Embedding probe falls back to embedding_fallback
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_key"}, clear=False):
            def mock_emb_probe(model_name: str) -> None:
                if model_name == self.settings["models"]["embedding"]:
                    raise RuntimeError("404 embedding model unavailable")

            emb_model, emb_warns = probe_embedding_model(self.settings, probe_fn=mock_emb_probe)
            self.assertEqual(emb_model, self.settings["models"]["embedding_fallback"])
            self.assertTrue(any("switched to fallback" in w for w in emb_warns))

        parsed = extract_json_payload("```json\n{\"events\": [1, 2]}\n```")
        self.assertEqual(parsed, {"events": [1, 2]})

    def test_startup_failure_preserves_existing_events_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "data" / "cache").mkdir(parents=True)
            (root / "logs").mkdir()
            write_json_atomic(root / "config" / "settings.json", self.settings)
            write_json_atomic(root / "config" / "sources.json", {"sources": []})
            existing_doc = {
                "schema_version": 2,
                "generated_at": "2026-12-13T10:00:00+07:00",
                "last_run_status": "published",
                "is_sample": False,
                "events": [
                    {
                        "id": "evt_keep",
                        "topic": "Việt Nam",
                        "headline": "Tin ổn định được giữ nguyên khi probe lỗi",
                        "summary": "Dữ liệu hiện có không được phép bị ghi đè.",
                        "score": 80.0,
                        "confidence": "primary_source",
                        "sources": [{"name": "WHO", "url": "https://www.who.int/news/item/keep-1", "tier": "primary", "role": "primary"}],
                        "status": "new",
                        "first_seen_at": format_iso_vn(now_vn()),
                        "last_updated_at": format_iso_vn(now_vn()),
                    }
                ],
                "also_noted": [],
            }
            write_json_atomic(root / "data" / "events.json", existing_doc)
            sample_article = [
                {
                    "url": "https://vnexpress.net/tin-moi-probe-fail-1.html",
                    "url_hash": "hash_probe_1",
                    "title": "Bộ Y tế ban hành hướng dẫn mới về phòng chống dịch bệnh mùa đông",
                    "summary": "Hướng dẫn áp dụng tại các cơ sở khám chữa bệnh trên toàn quốc.",
                    "published_at": format_iso_vn(now_vn()),
                    "tier": "quality",
                    "source_name": "VnExpress",
                    "topic_hint": "Sức khỏe cộng đồng",
                }
            ]

            def fail_all_probes(*_args, **_kwargs) -> None:
                raise RuntimeError("All models unavailable")

            with patch("pipeline.main.collect_all_sources", return_value=(sample_article, {"succeeded": 1, "failed": 0, "skipped": 0, "failures": [], "notes": []})), \
                 patch.dict(os.environ, {"GEMINI_API_KEY": "fake_key", "OPENROUTER_API_KEY": "fake_or"}, clear=False):
                res = run_pipeline(root, text_probe_fn=fail_all_probes)

            self.assertEqual(res["status"], "failed")
            self.assertTrue(any("events.json preserved" in e for e in res["errors"]))
            saved_events = read_json_safe(root / "data" / "events.json", {})
            self.assertEqual(saved_events["events"][0]["id"], "evt_keep")
            saved_log = read_json_safe(root / "logs" / "latest-run.json", {})
            self.assertEqual(saved_log["status"], "failed")
            self.assertEqual(len(saved_log.get("recent_runs", [])), 1)

    def test_degraded_embedding_fallback(self) -> None:
        arts = [{"url_hash": "x1", "title": "Giá dầu tăng mạnh", "summary": "Vượt 80 USD"}]
        quality = attach_embeddings(
            arts,
            seen_articles={},
            settings=self.settings,
            embed_fn=lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("Quota exceeded")),
        )
        self.assertEqual(quality, "degraded")
        self.assertIsNone(arts[0]["embedding"])

    def test_secret_redaction_and_atomic_history(self) -> None:
        secret = "AIzaSy" + "SecretKeyExample1234567890"
        redacted = redact_secrets(f"Error calling https://x.com?api-key={secret}", extra_secrets=[secret])
        self.assertNotIn(secret, redacted)

        with tempfile.TemporaryDirectory() as tmp:
            hist_dir = Path(tmp) / "history"
            now = now_vn()
            payload = {
                "schema_version": 2,
                "generated_at": format_iso_vn(now),
                "last_run_status": "published",
                "is_sample": False,
                "events": [
                    {
                        "id": "evt_1",
                        "topic": "Việt Nam",
                        "headline": "Tiêu đề thử nghiệm hợp lệ",
                        "summary": "Tóm tắt thử nghiệm đủ dài để kiểm tra.",
                        "score": 75.0,
                        "confidence": "single_source",
                        "sources": [{"name": "VnExpress", "url": "https://vnexpress.net/tin-1.html", "tier": "quality", "role": "primary"}],
                        "status": "new",
                        "first_seen_at": format_iso_vn(now),
                        "last_updated_at": format_iso_vn(now),
                    }
                ],
                "also_noted": [],
            }
            p1 = write_daily_history(hist_dir, payload, 48, ref_now=now)
            p2 = write_daily_history(hist_dir, payload, 48, ref_now=now)
            self.assertEqual(p1, p2)
            idx = read_json_safe(hist_dir / "index.json", {})
            self.assertEqual(len(idx.get("dates", [])), 1)

    def test_v1_backward_compatibility_and_no_change_zero_llm(self) -> None:
        # Schema v1 payload (no schema_version, no also_noted, no background/key_facts) validates cleanly
        v1_doc = {
            "generated_at": "2026-12-13T10:00:00+07:00",
            "last_run_status": "published",
            "events": [
                {
                    "id": "evt_keep",
                    "topic": "Việt Nam",
                    "headline": "Tin ổn định được giữ nguyên",
                    "summary": "Nội dung đã kiểm chứng trước đó không bị ghi đè.",
                    "score": 80.0,
                    "confidence": "primary_source",
                    "sources": [{"name": "WHO", "url": "https://www.who.int/news/item/101", "tier": "primary", "role": "primary"}],
                    "status": "new",
                    "first_seen_at": format_iso_vn(now_vn()),
                    "last_updated_at": format_iso_vn(now_vn()),
                }
            ],
        }
        self.assertTrue(validate_events_payload(v1_doc))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "data" / "cache").mkdir(parents=True)
            (root / "logs").mkdir()
            write_json_atomic(root / "config" / "settings.json", self.settings)
            write_json_atomic(root / "config" / "sources.json", {"sources": []})
            write_json_atomic(root / "data" / "events.json", v1_doc)

            with patch("pipeline.main.collect_all_sources", return_value=([], {"succeeded": 1, "failed": 0, "skipped": 0, "failures": [], "notes": []})):
                res = run_pipeline(root)

            self.assertEqual(res["status"], "no_change")
            self.assertEqual(res["llm_calls"], {"gemini": 0, "openrouter": 0})
            saved = read_json_safe(root / "data" / "events.json", {})
            self.assertEqual(saved["events"][0]["id"], "evt_keep")

    def test_make_zip_exclusions_and_secret_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / ".git" / "config").write_text("git-internal", encoding="utf-8")
            (root / "node_modules" / "pkg").mkdir(parents=True)
            (root / "node_modules" / "pkg" / "index.js").write_text("module.exports={};", encoding="utf-8")
            (root / "data" / "cache").mkdir(parents=True)
            (root / "data" / "cache" / "seen.json").write_text("{}", encoding="utf-8")
            (root / ".env").write_text("GEMINI_API_KEY=demo", encoding="utf-8")
            (root / ".env.local").write_text("GEMINI_API_KEY=demo", encoding="utf-8")
            (root / "index.html").write_text("<h1>OK</h1>", encoding="utf-8")

            files = collect_package_files(root)
            rel_names = {p.relative_to(root).as_posix() for p in files}
            self.assertEqual(rel_names, {"index.html"})

            zip_out = root / "out" / "clean.zip"
            built_path, count = build_release_zip(root, zip_out)
            self.assertEqual(count, 1)
            with zipfile.ZipFile(built_path, "r") as zf:
                self.assertEqual(zf.namelist(), ["index.html"])

            # Inject a realistic API key pattern into a staged file -> build must abort and block
            leaked = root / "config.js"
            leaked.write_text('const key = "' + "AIzaSy" + 'RealLookingSecretKey9876543210";', encoding="utf-8")
            blocked_out = root / "out" / "blocked.zip"
            with self.assertRaises(RuntimeError):
                build_release_zip(root, blocked_out)
            self.assertFalse(blocked_out.exists())

    def test_timezone_parsing(self) -> None:
        dt = parse_datetime("Sun, 13 Dec 2026 05:00:00 GMT")
        self.assertIsNotNone(dt)
        self.assertEqual(dt.hour, 12)  # 05:00 UTC == 12:00 Asia/Ho_Chi_Minh
        self.assertIsNone(parse_datetime("invalid-date"))


if __name__ == "__main__":
    unittest.main()
