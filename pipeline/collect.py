"""Step A: Collect articles from RSS/Atom/RDF feeds, Guardian Open Platform, Hacker News, and optional GDELT."""

from __future__ import annotations

import gzip
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from typing import Any

from pipeline.normalize import clean_text, normalize_url, parse_datetime, url_hash
from pipeline.store import now_vn, redact_secrets

try:
    import requests  # type: ignore
except ImportError:  # pragma: no cover
    requests = None

try:
    import feedparser  # type: ignore
except ImportError:  # pragma: no cover
    feedparser = None


def http_get_bytes(
    url: str,
    user_agent: str,
    timeout: int = 15,
    retries: int = 2,
    headers: dict[str, str] | None = None,
) -> bytes:
    """Fetch raw bytes with limited retries, explicit User-Agent, and gzip decompression."""
    req_headers = {
        "User-Agent": user_agent,
        "Accept-Encoding": "gzip, deflate",
    }
    if headers:
        req_headers.update(headers)

    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            if requests is not None:
                resp = requests.get(url, headers=req_headers, timeout=timeout)
                resp.raise_for_status()
                return resp.content
            req = urllib.request.Request(url, headers=req_headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding", "").lower() == "gzip" or raw[:2] == b"\x1f\x8b":
                    raw = gzip.decompress(raw)
                return raw
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(redact_secrets(f"HTTP GET failed for {url}: {last_err}"))


def _parse_rss_xml_stdlib(raw_bytes: bytes) -> list[dict[str, Any]]:
    """Fallback XML parser supporting RSS 2.0, RSS 1.0 (RDF), and Atom."""
    if raw_bytes[:2] == b"\x1f\x8b":
        raw_bytes = gzip.decompress(raw_bytes)
    root = ET.fromstring(raw_bytes)

    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
        "rss1": "http://purl.org/rss/1.0/",
        "dc": "http://purl.org/dc/elements/1.1/",
        "content": "http://purl.org/rss/1.0/modules/content/",
    }

    entries: list[dict[str, Any]] = []

    # RSS 2.0 items
    rss_items = root.findall(".//item")
    # RSS 1.0 RDF items
    rdf_items = root.findall(".//rss1:item", ns)
    for item in rss_items + rdf_items:
        title = item.findtext("title") or item.findtext("rss1:title", namespaces=ns) or ""
        link = item.findtext("link") or item.findtext("rss1:link", namespaces=ns) or ""
        desc = (
            item.findtext("content:encoded", namespaces=ns)
            or item.findtext("description")
            or item.findtext("rss1:description", namespaces=ns)
            or ""
        )
        pub = (
            item.findtext("pubDate")
            or item.findtext("dc:date", namespaces=ns)
            or item.findtext("published")
            or item.findtext("updated")
        )
        entries.append({"title": title, "link": link, "summary": desc, "published": pub})

    # Atom entries
    if not entries:
        for entry in root.findall(".//atom:entry", ns):
            title = entry.findtext("atom:title", namespaces=ns) or ""
            link = ""
            for link_el in entry.findall("atom:link", ns):
                rel = link_el.attrib.get("rel", "alternate")
                if rel == "alternate" and link_el.attrib.get("href"):
                    link = link_el.attrib["href"]
                    break
            if not link:
                first_link = entry.find("atom:link", ns)
                if first_link is not None:
                    link = first_link.attrib.get("href", "")
            desc = (
                entry.findtext("atom:content", namespaces=ns)
                or entry.findtext("atom:summary", namespaces=ns)
                or ""
            )
            pub = entry.findtext("atom:published", namespaces=ns) or entry.findtext("atom:updated", namespaces=ns)
            entries.append({"title": title, "link": link, "summary": desc, "published": pub})

    return entries


def parse_feed_entries(raw_bytes: bytes) -> list[dict[str, Any]]:
    if raw_bytes[:2] == b"\x1f\x8b":
        raw_bytes = gzip.decompress(raw_bytes)
    if feedparser is not None:
        parsed = feedparser.parse(raw_bytes)
        out: list[dict[str, Any]] = []
        for entry in parsed.get("entries", []):
            content_val = ""
            if entry.get("content") and isinstance(entry["content"], list):
                content_val = entry["content"][0].get("value", "")
            out.append(
                {
                    "title": entry.get("title", ""),
                    "link": entry.get("link", ""),
                    "summary": content_val or entry.get("summary") or entry.get("description") or "",
                    "published": entry.get("published") or entry.get("updated") or entry.get("dc_date"),
                }
            )
        if out:
            return out
    return _parse_rss_xml_stdlib(raw_bytes)


def _build_article(
    source: dict[str, Any],
    title: str,
    url: str,
    summary: str,
    published_dt: datetime | None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    norm_url = normalize_url(url)
    clean_title = clean_text(title)
    clean_summary = clean_text(summary)
    if not norm_url or not clean_title:
        return None
    art: dict[str, Any] = {
        "url": norm_url,
        "url_hash": url_hash(norm_url),
        "title": clean_title,
        "summary": clean_summary[:1200],
        "published_at": published_dt.isoformat(timespec="seconds") if published_dt else None,
        "source_id": source.get("id", source["name"]),
        "source_name": source["name"],
        "tier": source.get("tier", "quality"),
        "topic_hint": source.get("topic", "Quốc tế"),
        "language": source.get("language", "en"),
        "is_community": source.get("tier") == "community",
    }
    if extra:
        art.update(extra)
    return art


def collect_rss_source(source: dict[str, Any], settings: dict[str, Any]) -> list[dict[str, Any]]:
    raw = http_get_bytes(
        source["url"],
        user_agent=settings.get("user_agent", "BangTinSuKien/2.0"),
        timeout=int(settings.get("request_timeout_seconds", 15)),
        retries=int(settings.get("max_retries_per_provider", 2)),
    )
    entries = parse_feed_entries(raw)
    max_items = int(source.get("max_items", 20))
    articles: list[dict[str, Any]] = []
    for entry in entries[:max_items]:
        dt = parse_datetime(entry.get("published"))
        art = _build_article(
            source=source,
            title=entry.get("title", ""),
            url=entry.get("link", ""),
            summary=entry.get("summary", ""),
            published_dt=dt,
        )
        if art is not None:
            articles.append(art)
    return articles


def collect_guardian_source(source: dict[str, Any], settings: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
    api_key = os.environ.get("GUARDIAN_API_KEY", "").strip()
    if not api_key:
        return [], "skipped_missing_GUARDIAN_API_KEY"

    max_items = min(int(source.get("max_items", 15)), 50)
    params = urllib.parse.urlencode(
        {
            "api-key": api_key,
            "order-by": "newest",
            "page-size": max_items,
            "show-fields": "trailText,bodyText,headline",
        }
    )
    endpoint = source.get("url") or settings.get("endpoints", {}).get("guardian_search", "https://content.guardianapis.com/search")
    raw = http_get_bytes(
        f"{endpoint}?{params}",
        user_agent=settings.get("user_agent", "BangTinSuKien/2.0"),
        timeout=int(settings.get("request_timeout_seconds", 15)),
        retries=1,
    )
    payload = json.loads(raw.decode("utf-8"))
    results = payload.get("response", {}).get("results", [])
    articles: list[dict[str, Any]] = []
    for item in results:
        fields = item.get("fields") or {}
        dt = parse_datetime(item.get("webPublicationDate"))
        body_text = clean_text(fields.get("bodyText", ""))
        art = _build_article(
            source=source,
            title=fields.get("headline") or item.get("webTitle", ""),
            url=item.get("webUrl", ""),
            summary=fields.get("trailText", "") or body_text[:500],
            published_dt=dt,
            extra={"prefetched_body": body_text[: int(settings.get("max_article_chars_for_llm", 3500))]} if body_text else None,
        )
        if art is not None:
            articles.append(art)
    return articles, None


def collect_hackernews_source(source: dict[str, Any], settings: dict[str, Any]) -> list[dict[str, Any]]:
    base_url = (source.get("url") or settings.get("endpoints", {}).get("hackernews_base", "https://hacker-news.firebaseio.com/v0")).rstrip("/")
    timeout = int(settings.get("request_timeout_seconds", 15))
    user_agent = settings.get("user_agent", "BangTinSuKien/2.0")
    min_score = int(settings.get("hackernews_min_score", 80))
    max_candidates = int(settings.get("hackernews_max_candidates", 40))
    max_items = int(source.get("max_items", 15))

    top_raw = http_get_bytes(f"{base_url}/topstories.json", user_agent=user_agent, timeout=timeout, retries=1)
    story_ids = json.loads(top_raw.decode("utf-8"))[:max_candidates]

    articles: list[dict[str, Any]] = []
    for sid in story_ids:
        if len(articles) >= max_items:
            break
        try:
            item_raw = http_get_bytes(f"{base_url}/item/{sid}.json", user_agent=user_agent, timeout=timeout, retries=0)
            item = json.loads(item_raw.decode("utf-8"))
        except Exception:
            continue
        if not isinstance(item, dict) or item.get("type") != "story":
            continue
        ext_url = item.get("url", "")
        score = int(item.get("score") or 0)
        if not ext_url or score < min_score:
            continue
        dt = parse_datetime(item.get("time"))
        art = _build_article(
            source=source,
            title=item.get("title", ""),
            url=ext_url,
            summary=f"Thảo luận nổi bật trên Hacker News ({score} điểm, {item.get('descendants', 0)} bình luận): {item.get('title', '')}",
            published_dt=dt,
            extra={
                "hn_score": score,
                "hn_url": f"https://news.ycombinator.com/item?id={sid}",
            },
        )
        if art is not None:
            articles.append(art)
    return articles


def collect_all_sources(
    sources_cfg: list[dict[str, Any]],
    settings: dict[str, Any],
    is_first_run: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Collect from all enabled sources. Individual source errors never abort the run."""
    now_dt = now_vn()
    collect_window = timedelta(hours=int(settings.get("collect_window_hours", 36)))
    collected: list[dict[str, Any]] = []
    source_stats = {
        "succeeded": 0,
        "failed": 0,
        "skipped": 0,
        "failures": [],
        "notes": [],
    }

    for src in sources_cfg:
        if not src.get("enabled", True):
            source_stats["skipped"] += 1
            continue
        src_type = src.get("type", "rss")
        try:
            if src_type == "rss":
                items = collect_rss_source(src, settings)
                source_stats["succeeded"] += 1
            elif src_type == "guardian":
                items, note = collect_guardian_source(src, settings)
                if note:
                    source_stats["skipped"] += 1
                    source_stats["notes"].append(f"{src['name']}: {note}")
                else:
                    source_stats["succeeded"] += 1
            elif src_type == "hackernews":
                items = collect_hackernews_source(src, settings)
                source_stats["succeeded"] += 1
            else:
                source_stats["skipped"] += 1
                continue

            for art in items:
                pub_raw = art.get("published_at")
                pub_dt = parse_datetime(pub_raw) if pub_raw else None
                if is_first_run and pub_dt is not None and (now_dt - pub_dt) > collect_window:
                    continue
                if pub_dt is not None and (now_dt - pub_dt) > timedelta(hours=int(settings.get("cluster_time_window_hours", 72))):
                    continue
                collected.append(art)
        except Exception as exc:
            source_stats["failed"] += 1
            source_stats["failures"].append(
                {
                    "name": src.get("name", "unknown"),
                    "reason": redact_secrets(str(exc))[:200],
                }
            )

    return collected, source_stats


def fetch_gdelt_signal(query: str, settings: dict[str, Any], last_call_ts: float) -> tuple[int, float]:
    """Optional GDELT DOC 2.0 signal (disabled by default; respects >=5s spacing)."""
    if not settings.get("enable_gdelt_signal", False):
        return 0, last_call_ts
    delay = max(5.0, float(settings.get("gdelt_delay_seconds", 5.5)))
    elapsed = time.time() - last_call_ts
    if last_call_ts > 0 and elapsed < delay:
        time.sleep(delay - elapsed)
    endpoint = settings.get("endpoints", {}).get("gdelt_doc", "https://api.gdeltproject.org/api/v2/doc/doc")
    params = urllib.parse.urlencode(
        {
            "query": query[:120],
            "mode": "artlist",
            "maxrecords": 15,
            "format": "json",
            "timespan": "48h",
        }
    )
    now_ts = time.time()
    try:
        raw = http_get_bytes(
            f"{endpoint}?{params}",
            user_agent=settings.get("user_agent", "BangTinSuKien/2.0"),
            timeout=int(settings.get("request_timeout_seconds", 15)),
            retries=0,
        )
        data = json.loads(raw.decode("utf-8"))
        articles = data.get("articles") or []
        domains = {a.get("domain") for a in articles if isinstance(a, dict) and a.get("domain")}
        return len(domains), time.time()
    except Exception:
        return 0, now_ts
