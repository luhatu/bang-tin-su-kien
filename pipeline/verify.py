"""Step J: Strict article-level URL checks, schema v2 verification, per-source key_facts checks, and confidence."""

from __future__ import annotations

import re
import unicodedata
from typing import Any
from urllib.parse import urlparse

from pipeline.normalize import normalize_url


def is_valid_article_url(raw_url: str | None, collected_urls: set[str] | None = None) -> bool:
    """
    Reject non-https URLs, homepage/root domain URLs (path empty or '/'),
    and URLs not present in the run's collected article URL set (when provided).
    """
    if not raw_url or not isinstance(raw_url, str):
        return False
    parsed = urlparse(raw_url.strip())
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        return False
    path = (parsed.path or "").strip()
    if path in ("", "/"):
        return False
    if collected_urls is not None:
        norm = normalize_url(raw_url)
        if raw_url.strip() not in collected_urls and norm not in collected_urls:
            return False
    return True


def filter_valid_event_sources(
    sources: list[dict[str, Any]],
    collected_urls: set[str] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Filter sources to valid article-level HTTPS URLs and recompute independent_source_count."""
    valid: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    ind_cnt = 0
    for s in sources:
        if not isinstance(s, dict):
            continue
        if not is_valid_article_url(s.get("url"), collected_urls=collected_urls):
            continue
        copy_s = dict(s)
        valid.append(copy_s)
        if copy_s.get("tier") in ("primary", "wire", "quality") and not copy_s.get("syndicated_from"):
            if copy_s.get("name") not in seen_names:
                seen_names.add(copy_s["name"])
                ind_cnt += 1
    if valid and not any(s.get("role") == "primary" for s in valid):
        valid[0]["role"] = "primary"
    return valid, ind_cnt


def _normalize_number_token(token: str) -> str:
    cleaned = token.strip().rstrip("%")
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", cleaned):
        return re.sub(r"[.,]", "", cleaned)
    return cleaned.replace(",", ".")


def extract_numeric_tokens(text: str) -> set[str]:
    if not text:
        return set()
    raw = re.findall(r"\b\d+(?:[.,]\d+)?%?", text)
    return {_normalize_number_token(t) for t in raw}


def extract_proper_entities(text: str) -> set[str]:
    """Extract capitalized acronyms, CamelCase brand names, and mid-sentence proper names."""
    if not text:
        return set()
    entities: set[str] = set()
    for acr in re.findall(r"\b[A-ZĐ]{2,8}\b", text):
        if acr not in {"TP", "USD", "VND", "VN", "EU", "US", "UK", "AI", "GDP", "CPI", "EV", "THPT"}:
            entities.add(acr)
    for brand in re.findall(r"\b[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*\b", text):
        entities.add(brand)

    lower_prefix = r"(?<=[a-zàáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ0-9]\s)"
    cap_word = r"([A-ZÀÁÂÃÈÉÊÌÍÒÓÔÕÙÚĂĐĨŨƠƯ][a-zàáâãèéêìíòóôõùúăđĩũơưA-Z0-9\-]{2,})"
    stop_words = {
        "theo", "trong", "khi", "sau", "từ", "với", "tại", "về", "ngày", "tháng", "năm",
        "tuy", "nhưng", "nguồn", "chưa", "việt", "nam", "trung", "quốc", "hoa", "kỳ",
        "anh", "pháp", "đức", "nhật", "hàn", "nga", "mỹ", "châu", "thế", "giới",
    }
    for m in re.finditer(lower_prefix + cap_word, text):
        word = m.group(1)
        if word.lower() not in stop_words:
            entities.add(word)
    return entities


def _article_corpus(art: dict[str, Any], candidate: dict[str, Any]) -> str:
    parts = [art.get("source_name", ""), art.get("title", ""), art.get("summary", ""), art.get("prefetched_body", "")]
    if candidate.get("extracted_text") and candidate.get("extracted_source_url") in (None, art.get("url")):
        parts.append(candidate["extracted_text"])
    return unicodedata.normalize("NFC", " ".join(p for p in parts if p))


def build_source_corpus(candidate: dict[str, Any]) -> str:
    parts: list[str] = []
    for art in candidate.get("articles", []):
        parts.append(art.get("source_name", ""))
        parts.append(art.get("title", ""))
        parts.append(art.get("summary", ""))
        if art.get("prefetched_body"):
            parts.append(art["prefetched_body"])
    if candidate.get("extracted_text"):
        parts.append(candidate["extracted_text"])
    if candidate.get("existing_event"):
        parts.append(candidate["existing_event"].get("headline", ""))
        parts.append(candidate["existing_event"].get("summary", ""))
    return unicodedata.normalize("NFC", " ".join(parts))


def _check_text_against_corpus(text: str, corpus_lower: str, corpus_nums: set[str]) -> list[str]:
    errs: list[str] = []
    nums = extract_numeric_tokens(text)
    missing_nums = [n for n in sorted(nums) if n not in corpus_nums]
    if missing_nums:
        errs.append(f"unverified numbers: {', '.join(missing_nums[:4])}")
    ents = extract_proper_entities(text)
    missing_ents = [e for e in sorted(ents) if e.lower() not in corpus_lower]
    if missing_ents:
        errs.append(f"unverified entities: {', '.join(missing_ents[:4])}")
    return errs


def _truncate_words(text: str, max_words: int) -> str:
    words = text.strip().split()
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[:max_words]).rstrip(".,;:") + "…"


def verify_edited_event(
    edited: dict[str, Any],
    candidate: dict[str, Any],
    settings: dict[str, Any],
) -> tuple[bool, list[str], dict[str, Any] | None]:
    """
    Validate schema v2, lengths, content_basis constraints, numbers/entities against source text,
    and per-source verification for key_facts (dropping invalid key_facts items without discarding whole event).
    """
    errors: list[str] = []
    if not isinstance(edited, dict):
        return False, ["Output is not a JSON object"], None

    topics = set(settings.get("topics", []))
    max_hl = int(settings.get("max_headline_chars", 160))
    max_sum = int(settings.get("max_summary_chars", 420))
    max_det_sum = int(settings.get("max_detail_summary_chars", 950))
    max_snip_words = int(settings.get("max_snippet_words", 25))

    headline = str(edited.get("headline") or "").strip()
    summary = str(edited.get("summary") or "").strip()
    topic = str(edited.get("topic") or candidate.get("topic") or "Quốc tế").strip()
    update_note = edited.get("update_note")
    caveats = str(edited.get("caveats") or "").strip()

    if len(headline) < 8:
        errors.append("headline too short")
    if len(headline) > max_hl:
        errors.append(f"headline exceeds {max_hl} chars")
    if len(summary) < 20:
        errors.append("summary too short")
    if len(summary) > max_sum:
        errors.append(f"summary exceeds {max_sum} chars")
    if topics and topic not in topics:
        topic = candidate.get("topic", "Quốc tế")

    corpus = build_source_corpus(candidate)
    corpus_lower = corpus.lower()
    corpus_nums = extract_numeric_tokens(corpus)

    detail = edited.get("detail")
    background: str | None = None
    what_to_watch: str | None = None
    key_facts: list[dict[str, str]] | None = None

    if candidate.get("content_basis") != "full_article":
        detail = None
    elif detail is not None:
        if not isinstance(detail, dict):
            errors.append("detail must be an object or null")
        else:
            d_sum = str(detail.get("summary") or "").strip()
            kps = detail.get("key_points")
            why = str(detail.get("why_it_matters") or "").strip()
            if len(d_sum) < 40 or len(d_sum) > max_det_sum:
                errors.append("detail.summary length out of bounds")
            if not isinstance(kps, list) or not (1 <= len(kps) <= 4):
                errors.append("detail.key_points must contain 1-4 items")
            else:
                kps = [str(k).strip()[:220] for k in kps if str(k).strip()]
            if not why or len(why) > 320:
                errors.append("detail.why_it_matters invalid length")
            detail = {"summary": d_sum, "key_points": kps or [], "why_it_matters": why}

        # P1.1 & P1.3 optional/enriched fields when detail is present
        raw_bg = edited.get("background")
        if isinstance(raw_bg, str) and raw_bg.strip():
            bg_clean = raw_bg.strip()[:360]
            if not _check_text_against_corpus(bg_clean, corpus_lower, corpus_nums):
                background = bg_clean

        raw_watch = edited.get("what_to_watch")
        if isinstance(raw_watch, str) and raw_watch.strip():
            watch_clean = raw_watch.strip()[:240]
            if not _check_text_against_corpus(watch_clean, corpus_lower, corpus_nums):
                what_to_watch = watch_clean

        raw_facts = edited.get("key_facts")
        if isinstance(raw_facts, list):
            arts_by_url = {
                normalize_url(a.get("url", "")): a
                for a in candidate.get("articles", [])
                if a.get("url")
            }
            verified_facts: list[dict[str, str]] = []
            for kf in raw_facts[:5]:
                if not isinstance(kf, dict):
                    continue
                label = str(kf.get("label") or "").strip()[:80]
                value = str(kf.get("value") or "").strip()[:140]
                src_url = str(kf.get("source_url") or "").strip()
                norm_src = normalize_url(src_url)
                if not label or not value or norm_src not in arts_by_url:
                    continue
                src_art = arts_by_url[norm_src]
                src_corpus = _article_corpus(src_art, candidate)
                src_nums = extract_numeric_tokens(src_corpus)
                if not _check_text_against_corpus(value, src_corpus.lower(), src_nums):
                    verified_facts.append({"label": label, "value": value, "source_url": src_art["url"]})
            key_facts = verified_facts if len(verified_facts) >= 2 else (verified_facts or None)

    # Check core texts against source corpus
    core_blocks = [headline, summary]
    if isinstance(detail, dict):
        core_blocks.append(detail.get("summary", ""))
        core_blocks.extend(detail.get("key_points", []))
        core_blocks.append(detail.get("why_it_matters", ""))
    if isinstance(update_note, str) and update_note.strip():
        core_blocks.append(update_note.strip())

    for block in core_blocks:
        errors.extend(_check_text_against_corpus(block, corpus_lower, corpus_nums))

    if errors:
        return False, errors, None

    # Validate source_notes (angle + <=25 word snippet) keyed by normalized URL
    source_notes_map: dict[str, dict[str, str]] = {}
    raw_notes = edited.get("source_notes")
    if isinstance(raw_notes, list):
        for sn in raw_notes:
            if not isinstance(sn, dict):
                continue
            norm_u = normalize_url(str(sn.get("url") or ""))
            if not norm_u:
                continue
            angle = str(sn.get("angle") or "").strip()[:200]
            snippet = _truncate_words(str(sn.get("snippet") or ""), max_snip_words)
            if angle or snippet:
                source_notes_map[norm_u] = {"angle": angle, "snippet": snippet}

    # Validate corroboration_note: drop if ungrounded entity or falls outside cluster sources
    corroboration_note: str | None = None
    raw_corr = edited.get("corroboration_note")
    if isinstance(raw_corr, str) and raw_corr.strip():
        corr_clean = raw_corr.strip()[:260]
        known_names = {a.get("source_name", "").lower() for a in candidate.get("articles", [])}
        if any(name and name in corr_clean.lower() for name in known_names):
            corroboration_note = corr_clean

    sanitized = {
        "topic": topic,
        "headline": headline,
        "summary": summary,
        "detail": detail,
        "background": background,
        "what_to_watch": what_to_watch,
        "key_facts": key_facts,
        "corroboration_note": corroboration_note,
        "source_notes_map": source_notes_map,
        "update_note": str(update_note).strip()[:300] if isinstance(update_note, str) and update_note.strip() else None,
        "caveats": caveats[:260] if caveats else None,
    }
    return True, [], sanitized


def assign_confidence(sources: list[dict[str, Any]], independent_source_count: int) -> str:
    """P0.4 confidence levels: primary_source | multi_source | single_source."""
    if any(s.get("tier") == "primary" for s in sources):
        return "primary_source"
    if independent_source_count >= 2:
        return "multi_source"
    return "single_source"
