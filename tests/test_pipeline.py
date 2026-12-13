"""Automated test suite (compatible with both pytest and python -m unittest)."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from pipeline.cluster import (
    annotate_syndication_and_count_sources,
    cluster_new_articles,
    match_clusters_to_existing_events,
)
from pipeline.embed import attach_embeddings
from pipeline.llm import (
    LLMUsageTracker,
    call_llm_with_fallback,
    extract_json_payload,
)
from pipeline.main import run_pipeline
from pipeline.normalize import (
    is_promotional_or_low_quality,
    normalize_url,
    parse_datetime,
    url_hash,
)
from pipeline.rank import compute_event_score, select_events_with_quotas
from pipeline.store import (
    format_iso_vn,
    now_vn,
    read_json_safe,
    redact_secrets,
    write_daily_history,
    write_json_atomic,
)
from pipeline.verify import assign_confidence, verify_edited_event

ROOT_DIR = Path(__file__).resolve().parent.parent


class TestPipelineCore(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = read_json_safe(ROOT_DIR / "config" / "settings.json", {})

    def test_url_normalization_and_dedup(self) -> None:
        u1 = "HTTPS://VnExpress.net/tin-tuc/thoi-su/?utm_source=fb&fbclid=abc123&b=2&a=1#section"
        u2 = "https://vnexpress.net/tin-tuc/thoi-su?a=1&b=2"
        self.assertEqual(normalize_url(u1), u2)
        self.assertEqual(url_hash(u1), url_hash(u2))
        self.assertEqual(normalize_url("javascript:alert(1)"), "")

    def test_prefilter_promo(self) -> None:
        self.assertTrue(is_promotional_or_low_quality("[QC] Giảm giá sốc 50% mua ngay", "Mã giảm giá", "https://example.com"))
        self.assertTrue(is_promotional_or_low_quality("Ngắn", "Tóm tắt", "https://example.com"))
        self.assertFalse(
            is_promotional_or_low_quality(
                "WHO cảnh báo nguy cơ bùng phát cúm mùa chủng mới tại châu Á",
                "Cơ quan y tế kêu gọi tăng cường giám sát dịch tễ.",
                "https://www.who.int/news/item",
            )
        )

    def test_clustering_cross_lingual_and_time_window(self) -> None:
        now = now_vn()
        # Two cross-lingual articles on the same event with high cosine similarity
        art_vi = {
            "url": "https://vnexpress.net/a",
            "url_hash": "h1",
            "title": "WHO cảnh báo cúm mùa tại Tây Thái Bình Dương",
            "summary": "Tăng cường tiêm phòng.",
            "published_at": format_iso_vn(now),
            "tier": "quality",
            "source_name": "VnExpress",
            "embedding": [0.9, 0.4, 0.1],
        }
        art_en = {
            "url": "https://www.who.int/b",
            "url_hash": "h2",
            "title": "WHO urges flu surveillance in Western Pacific",
            "summary": "Expand vaccination.",
            "published_at": format_iso_vn(now - timedelta(hours=2)),
            "tier": "primary",
            "source_name": "WHO News",
            "embedding": [0.89, 0.42, 0.11],
        }
        # Different event in same domain (orthogonal embedding)
        art_diff = {
            "url": "https://bbc.com/c",
            "url_hash": "h3",
            "title": "New battery breakthrough in Nature",
            "summary": "Solid state cell.",
            "published_at": format_iso_vn(now - timedelta(hours=1)),
            "tier": "quality",
            "source_name": "BBC",
            "embedding": [0.05, 0.1, 0.99],
        }
        # Same embedding as art_vi but outside 72h window
        art_old = {
            "url": "https://tuoitre.vn/d",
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
                "sources": [{"name": "WHO News", "url": "https://who.int/1", "tier": "primary", "role": "primary", "syndicated_from": None}],
                "score": 80.0,
            }
        ]
        event_vectors = {"evt_1": {"vector": [0.9, 0.4, 0.1], "updated_at": format_iso_vn(now - timedelta(hours=8))}}

        # Case 1: Repost within 2 hours with identical wording -> has_new_development=False
        repost_cluster = {
            "cluster_id": "clu_1",
            "centroid": [0.9, 0.4, 0.1],
            "articles": [
                {
                    "url": "https://bbc.com/flu-repost",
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

        # Case 2: Substantive update 8h later with different wording -> has_new_development=True
        update_cluster = {
            "cluster_id": "clu_2",
            "centroid": [0.89, 0.41, 0.12],
            "articles": [
                {
                    "url": "https://who.int/update-2",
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

    def test_syndication_and_independent_source_counting(self) -> None:
        articles = [
            {
                "url": "https://a.com/1",
                "title": "Fed holds rates steady at 4.5%",
                "summary": "According to Reuters, the Federal Reserve kept benchmark rates unchanged on Wednesday amid inflation data.",
                "tier": "quality",
                "source_name": "CNBC",
                "published_at": "2026-12-13T10:00:00+07:00",
            },
            {
                "url": "https://b.com/2",
                "title": "Fed keeps rates unchanged",
                "summary": "Reuters reports that the Federal Reserve held benchmark rates steady on Wednesday.",
                "tier": "quality",
                "source_name": "Al Jazeera",
                "published_at": "2026-12-13T10:20:00+07:00",
            },
            {
                "url": "https://c.com/3",
                "title": "HN discussion on Fed",
                "summary": "Community thread",
                "tier": "community",
                "source_name": "Hacker News",
                "published_at": "2026-12-13T11:00:00+07:00",
            },
            {
                "url": "https://d.com/4",
                "title": "Fed summary",
                "summary": "University digest",
                "tier": "aggregator",
                "source_name": "ScienceDaily",
                "published_at": "2026-12-13T11:10:00+07:00",
            },
        ]
        sources, ind_count = annotate_syndication_and_count_sources(articles)
        # CNBC + Al Jazeera both cite Reuters -> 1 independent confirming source; HN & aggregator never count
        self.assertEqual(ind_count, 1)
        self.assertEqual(assign_confidence(sources, ind_count), "single_source")
        self.assertTrue(any(s["syndicated_from"] == "Reuters" for s in sources))

    def test_scoring_and_topic_quotas(self) -> None:
        now = now_vn()
        sources = [
            {"name": "WHO News", "url": "https://who.int/1", "tier": "primary", "published_at": format_iso_vn(now)},
            {"name": "BBC", "url": "https://bbc.com/1", "tier": "quality", "published_at": format_iso_vn(now)},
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

        promo_score = compute_event_score(
            {"importance": 3, "freshness": 3, "impact": 3, "is_promotional": True, "lacks_facts": True},
            [{"name": "Blog", "url": "https://x.com", "tier": "quality", "published_at": None}],
            independent_source_count=1,
            topic="Việt Nam",
            settings=self.settings,
            ref_now=now,
        )
        self.assertLess(promo_score, self.settings["min_score"])

        cands = [
            {"candidate_id": "1", "topic": "Công nghệ & AI", "score": 90},
            {"candidate_id": "2", "topic": "Công nghệ & AI", "score": 85},
            {"candidate_id": "3", "topic": "Công nghệ & AI", "score": 82},  # Exceeds max_per_topic=2
            {"candidate_id": "4", "topic": "Khoa học", "score": 70},
            {"candidate_id": "5", "topic": "Khoa học", "score": 45},       # Below min_score=60
        ]
        selected = select_events_with_quotas(cands, self.settings)
        self.assertEqual([c["candidate_id"] for c in selected], ["1", "2", "4"])

    def test_verify_ai_output_and_hallucination_guard(self) -> None:
        cand = {
            "candidate_id": "c1",
            "topic": "Khoa học",
            "content_basis": "full_article",
            "articles": [
                {
                    "title": "Pin thể rắn mới của Toyota đạt mật độ cao hơn 40%",
                    "summary": "Nghiên cứu công bố trên Nature cho thấy pin giữ 85% dung lượng sau 1.000 chu kỳ.",
                }
            ],
            "extracted_text": "Nhóm nghiên cứu tại Tokyo công bố thử nghiệm với 1.000 chu kỳ sạc.",
        }
        # Valid output matching source numbers and entities
        valid_ai = {
            "topic": "Khoa học",
            "headline": "Pin thể rắn mới của Toyota tăng 40% mật độ năng lượng",
            "summary": "Nghiên cứu trên tạp chí Nature ghi nhận pin duy trì 85% dung lượng sau 1.000 chu kỳ sạc.",
            "detail": {
                "summary": "Nhóm nghiên cứu tại Tokyo công bố thiết kế pin mới trên Nature với mức tăng 40% mật độ và giữ 85% dung lượng sau 1.000 chu kỳ.",
                "key_points": ["Tăng 40% mật độ", "Giữ 85% dung lượng", "Thử nghiệm 1.000 chu kỳ"],
                "why_it_matters": "Cải thiện an toàn và quãng đường xe điện.",
            },
        }
        ok, errs, sanitized = verify_edited_event(valid_ai, cand, self.settings)
        self.assertTrue(ok, msg=f"Unexpected errors: {errs}")
        self.assertIsNotNone(sanitized)

        # Hallucinated percentage 99% and organization SpaceX not in source
        bad_ai = dict(valid_ai, summary="Nghiên cứu giúp SpaceX tăng hiệu suất 99% trong năm 2035.")
        ok_bad, errs_bad, _ = verify_edited_event(bad_ai, cand, self.settings)
        self.assertFalse(ok_bad)
        self.assertTrue(any("unverified numbers" in e for e in errs_bad))

        # RSS description must never carry detail
        cand_rss = dict(cand, content_basis="rss_description")
        ok_rss, _, sanitized_rss = verify_edited_event(valid_ai, cand_rss, self.settings)
        self.assertTrue(ok_rss)
        self.assertIsNone(sanitized_rss["detail"])

    def test_llm_fallback_and_quota(self) -> None:
        tracker = LLMUsageTracker(self.settings)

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
        self.assertEqual(tracker.calls["openrouter"], 1)

        # Parse JSON wrapped in markdown fences
        parsed = extract_json_payload("```json\n{\"events\": [1, 2]}\n```")
        self.assertEqual(parsed, {"events": [1, 2]})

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
        secret = "AIzaSySecretKeyExample1234567890"
        redacted = redact_secrets(f"Error calling https://x.com?api-key={secret}", extra_secrets=[secret])
        self.assertNotIn(secret, redacted)

        with tempfile.TemporaryDirectory() as tmp:
            hist_dir = Path(tmp) / "history"
            now = now_vn()
            payload = {
                "generated_at": format_iso_vn(now),
                "last_run_status": "published",
                "events": [
                    {
                        "id": "evt_1",
                        "topic": "Việt Nam",
                        "headline": "Tiêu đề thử nghiệm hợp lệ",
                        "summary": "Tóm tắt thử nghiệm đủ dài để kiểm tra.",
                        "score": 75.0,
                        "confidence": "single_source",
                        "sources": [{"name": "VnExpress", "url": "https://vnexpress.net", "tier": "quality", "role": "primary"}],
                        "status": "new",
                        "first_seen_at": format_iso_vn(now),
                        "last_updated_at": format_iso_vn(now),
                    }
                ],
            }
            p1 = write_daily_history(hist_dir, payload, 48, ref_now=now)
            p2 = write_daily_history(hist_dir, payload, 48, ref_now=now)
            self.assertEqual(p1, p2)
            idx = read_json_safe(hist_dir / "index.json", {})
            self.assertEqual(len(idx.get("dates", [])), 1)

    def test_no_change_makes_zero_llm_calls_and_preserves_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "data" / "cache").mkdir(parents=True)
            (root / "logs").mkdir()
            write_json_atomic(root / "config" / "settings.json", self.settings)
            write_json_atomic(root / "config" / "sources.json", {"sources": []})
            existing_doc = {
                "generated_at": "2026-12-13T10:00:00+07:00",
                "last_run_status": "published",
                "events": [
                    {
                        "id": "evt_keep",
                        "topic": "Việt Nam",
                        "headline": "Tin ổn định được giữ nguyên",
                        "summary": "Nội dung đã kiểm chứng trước đó không bị ghi đè.",
                        "score": 80.0,
                        "confidence": "official",
                        "sources": [{"name": "WHO", "url": "https://who.int", "tier": "primary", "role": "primary"}],
                        "status": "new",
                        "first_seen_at": format_iso_vn(now_vn()),
                        "last_updated_at": format_iso_vn(now_vn()),
                    }
                ],
            }
            write_json_atomic(root / "data" / "events.json", existing_doc)

            with patch("pipeline.main.collect_all_sources", return_value=([], {"succeeded": 1, "failed": 0, "skipped": 0, "failures": [], "notes": []})):
                res = run_pipeline(root)

            self.assertEqual(res["status"], "no_change")
            self.assertEqual(res["llm_calls"], {"gemini": 0, "openrouter": 0})
            saved = read_json_safe(root / "data" / "events.json", {})
            self.assertEqual(saved["events"][0]["id"], "evt_keep")

    def test_timezone_parsing(self) -> None:
        dt = parse_datetime("Sun, 13 Dec 2026 05:00:00 GMT")
        self.assertIsNotNone(dt)
        self.assertEqual(dt.hour, 12)  # 05:00 UTC == 12:00 Asia/Ho_Chi_Minh
        self.assertIsNone(parse_datetime("invalid-date"))


if __name__ == "__main__":
    unittest.main()
