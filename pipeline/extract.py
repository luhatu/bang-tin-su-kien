"""Step H: Selective full-text extraction for top-ranked events using Trafilatura (with safe HTML fallback)."""

from __future__ import annotations

import re
from typing import Any

from pipeline.collect import http_get_bytes
from pipeline.normalize import clean_text

try:
    import trafilatura  # type: ignore
except ImportError:  # pragma: no cover
    trafilatura = None

TIER_PRIORITY = {"primary": 5, "wire": 4, "quality": 3, "aggregator": 2, "community": 1}


def _extract_paragraphs_fallback(html_text: str) -> str:
    """Lightweight fallback extractor when trafilatura is not installed."""
    paragraphs = re.findall(r"<p\b[^>]*>(.*?)</p>", html_text, flags=re.IGNORECASE | re.DOTALL)
    cleaned = [clean_text(p) for p in paragraphs]
    useful = [p for p in cleaned if len(p) >= 40]
    return " ".join(useful)


def extract_article_text(url: str, settings: dict[str, Any]) -> str | None:
    """Fetch and extract main text from a single URL with strict timeout and char cap."""
    max_chars = int(settings.get("max_article_chars_for_llm", 3500))
    timeout = int(settings.get("request_timeout_seconds", 15))
    user_agent = settings.get("user_agent", "BangTinSuKien/2.0")

    try:
        raw = http_get_bytes(url, user_agent=user_agent, timeout=timeout, retries=1)
        html_str = raw.decode("utf-8", errors="replace")
    except Exception:
        return None

    # Skip obvious paywall/login blockers
    lower_head = html_str[:8000].lower()
    if any(marker in lower_head for marker in ("subscribe to read", "sign in to continue reading", "paywall")):
        return None

    extracted: str | None = None
    if trafilatura is not None:
        try:
            extracted = trafilatura.extract(
                html_str,
                include_comments=False,
                include_tables=False,
                favor_precision=True,
            )
        except Exception:
            extracted = None

    if not extracted:
        extracted = _extract_paragraphs_fallback(html_str)

    cleaned = clean_text(extracted)
    if len(cleaned) < 220:
        return None
    return cleaned[:max_chars]


def enrich_top_events_with_fulltext(
    selected_candidates: list[dict[str, Any]],
    settings: dict[str, Any],
    extractor_fn: Any = None,
) -> None:
    """Extract full text ONLY for top fulltext_top_n candidates from their highest-tier source."""
    top_n = int(settings.get("fulltext_top_n", 3))
    max_chars = int(settings.get("max_article_chars_for_llm", 3500))
    fn = extractor_fn or extract_article_text

    for idx, cand in enumerate(selected_candidates):
        articles = cand.get("articles", [])
        sorted_arts = sorted(
            articles,
            key=lambda a: TIER_PRIORITY.get(a.get("tier", "quality"), 0),
            reverse=True,
        )

        prefetched_art = next((a for a in sorted_arts if a.get("prefetched_body")), None)
        if idx < top_n:
            if prefetched_art and len(prefetched_art.get("prefetched_body", "")) >= 220:
                cand["extracted_text"] = prefetched_art["prefetched_body"][:max_chars]
                cand["extracted_source_url"] = prefetched_art["url"]
                cand["content_basis"] = "full_article"
                continue
            extracted = None
            extracted_url = None
            for art in sorted_arts[:2]:
                if art.get("tier") == "community":
                    continue
                extracted = fn(art["url"], settings)
                if extracted:
                    extracted_url = art["url"]
                    break
            if extracted:
                cand["extracted_text"] = extracted
                cand["extracted_source_url"] = extracted_url
                cand["content_basis"] = "full_article"
            else:
                cand["extracted_text"] = ""
                cand["extracted_source_url"] = None
                cand["content_basis"] = "rss_description"
        else:
            cand["extracted_text"] = ""
            cand["extracted_source_url"] = None
            cand["content_basis"] = "rss_description"
