"""Step J: Deterministic validation of AI output schema, lengths, numbers, entities, and confidence labels."""

from __future__ import annotations

import re
import unicodedata
from typing import Any


def _normalize_number_token(token: str) -> str:
    """Normalize commas/dots in numeric tokens so 1,5 and 1.5 or 1.000 and 1000 compare consistently."""
    cleaned = token.strip().rstrip("%")
    # Thousands separators like 1.000.000 or 1,000,000
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", cleaned):
        return re.sub(r"[.,]", "", cleaned)
    return cleaned.replace(",", ".")


def extract_numeric_tokens(text: str) -> set[str]:
    if not text:
        return set()
    raw = re.findall(r"\b\d+(?:[.,]\d+)?%?", text)
    return {_normalize_number_token(t) for t in raw}


def extract_proper_entities(text: str) -> set[str]:
    """
    Extract capitalized acronyms (e.g. WHO, NASA), CamelCase/brand names (OpenAI, SpaceX),
    and mid-sentence proper names (preceded by a lowercase word, not sentence-initial).
    """
    if not text:
        return set()
    entities: set[str] = set()
    # Acronyms >= 2 uppercase letters
    for acr in re.findall(r"\b[A-ZĐ]{2,8}\b", text):
        if acr not in {"TP", "USD", "VND", "VN", "EU", "US", "UK", "AI", "GDP", "CPI", "EV", "THPT"}:
            entities.add(acr)

    # CamelCase or mixed-case brand/tech names anywhere (e.g. OpenAI, SpaceX, ChatGPT)
    for brand in re.findall(r"\b[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*\b", text):
        entities.add(brand)

    # Mid-sentence capitalized proper names preceded by a lowercase word + whitespace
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


def build_source_corpus(candidate: dict[str, Any]) -> str:
    parts: list[str] = []
    for art in candidate.get("articles", []):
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


def verify_edited_event(
    edited: dict[str, Any],
    candidate: dict[str, Any],
    settings: dict[str, Any],
) -> tuple[bool, list[str], dict[str, Any] | None]:
    """
    Validate schema, lengths, content_basis constraints, and verify numbers/proper entities against source text.
    Returns (is_valid, error_reasons, sanitized_event_fields).
    """
    errors: list[str] = []
    if not isinstance(edited, dict):
        return False, ["Output is not a JSON object"], None

    topics = set(settings.get("topics", []))
    max_hl = int(settings.get("max_headline_chars", 160))
    max_sum = int(settings.get("max_summary_chars", 420))
    max_det_sum = int(settings.get("max_detail_summary_chars", 950))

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

    detail = edited.get("detail")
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

    # Check numbers and proper entities against provided source corpus
    corpus = build_source_corpus(candidate)
    corpus_lower = corpus.lower()
    corpus_nums = extract_numeric_tokens(corpus)

    generated_texts = [headline, summary]
    if isinstance(detail, dict):
        generated_texts.append(detail.get("summary", ""))
        generated_texts.extend(detail.get("key_points", []))
        generated_texts.append(detail.get("why_it_matters", ""))
    if isinstance(update_note, str) and update_note.strip():
        generated_texts.append(update_note.strip())

    gen_nums: set[str] = set()
    gen_entities: set[str] = set()
    for block in generated_texts:
        gen_nums.update(extract_numeric_tokens(block))
        gen_entities.update(extract_proper_entities(block))

    missing_nums = [n for n in sorted(gen_nums) if n not in corpus_nums]
    if missing_nums:
        errors.append(f"unverified numbers not in source: {', '.join(missing_nums[:5])}")

    missing_entities = [e for e in sorted(gen_entities) if e.lower() not in corpus_lower]
    if len(missing_entities) > 0:
        errors.append(f"unverified entities not in source: {', '.join(missing_entities[:5])}")

    if errors:
        return False, errors, None

    sanitized = {
        "topic": topic,
        "headline": headline,
        "summary": summary,
        "detail": detail,
        "update_note": str(update_note).strip()[:300] if isinstance(update_note, str) and update_note.strip() else None,
        "caveats": caveats[:260] if caveats else None,
    }
    return True, [], sanitized


def assign_confidence(sources: list[dict[str, Any]], independent_source_count: int) -> str:
    if any(s.get("tier") == "primary" for s in sources):
        return "official"
    if independent_source_count >= 2:
        return "multi_source"
    return "single_source"
