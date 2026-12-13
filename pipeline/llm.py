"""LLM integration (Gemini primary + OpenRouter fallback), quota guardrails, and safe JSON parsing."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from typing import Any

from pipeline.store import redact_secrets

try:
    import requests  # type: ignore
except ImportError:  # pragma: no cover
    requests = None


class LLMUsageTracker:
    """Tracks per-provider call counts and enforces OpenRouter per-run ceiling."""

    def __init__(self, settings: dict[str, Any]) -> None:
        self.openrouter_max_calls = int(settings.get("openrouter_max_calls_per_run", 4))
        self.max_retries = int(settings.get("max_retries_per_provider", 2))
        self.timeout = int(settings.get("llm_timeout_seconds", 45))
        self.calls = {"gemini": 0, "openrouter": 0}
        self.models_used: list[str] = []
        self.errors: list[str] = []

    def can_call_openrouter(self) -> bool:
        return self.calls["openrouter"] < self.openrouter_max_calls


def extract_json_payload(raw_text: str) -> Any:
    """Parse JSON safely, stripping markdown fences or surrounding prose if present."""
    if not raw_text or not isinstance(raw_text, str):
        raise ValueError("Empty LLM response")
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, flags=re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Try locating outermost object or array
    obj_start = cleaned.find("{")
    arr_start = cleaned.find("[")
    starts = [i for i in (obj_start, arr_start) if i != -1]
    if not starts:
        raise ValueError("No JSON object or array found in response")
    start = min(starts)
    end_char = "}" if cleaned[start] == "{" else "]"
    end = cleaned.rfind(end_char)
    if end <= start:
        raise ValueError("Malformed JSON boundaries in response")
    return json.loads(cleaned[start : end + 1])


def _http_post_json(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
    if requests is not None:
        resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {redact_secrets(resp.text[:300])}")
        return resp.json()
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _call_gemini_json(
    prompt: str,
    system_instruction: str,
    settings: dict[str, Any],
    tracker: LLMUsageTracker,
    max_output_tokens: int = 4096,
) -> tuple[Any, str]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("Missing GEMINI_API_KEY")

    model = settings.get("models", {}).get("text_primary", "gemini-2.5-flash")
    base = settings.get("endpoints", {}).get("gemini_base", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    url = f"{base}/models/{model}:generateContent"
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }
    body = {
        "systemInstruction": {"parts": [{"text": system_instruction}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.2,
            "maxOutputTokens": max_output_tokens,
        },
    }

    last_err: Exception | None = None
    for attempt in range(tracker.max_retries + 1):
        try:
            tracker.calls["gemini"] += 1
            data = _http_post_json(url, headers, body, tracker.timeout)
            candidates = data.get("candidates") or []
            if not candidates:
                raise RuntimeError("Gemini returned no candidates")
            parts = candidates[0].get("content", {}).get("parts", [])
            text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
            parsed = extract_json_payload(text)
            if model not in tracker.models_used:
                tracker.models_used.append(model)
            return parsed, model
        except Exception as exc:
            last_err = exc
            if attempt < tracker.max_retries:
                time.sleep(1.5 * (2**attempt))

    raise RuntimeError(redact_secrets(f"Gemini failed: {last_err}"))


def _call_openrouter_json(
    prompt: str,
    system_instruction: str,
    settings: dict[str, Any],
    tracker: LLMUsageTracker,
    max_output_tokens: int = 3500,
) -> tuple[Any, str]:
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("Missing OPENROUTER_API_KEY")

    model = settings.get("models", {}).get("text_fallback", "openrouter/free")
    url = settings.get("endpoints", {}).get("openrouter_chat", "https://openrouter.ai/api/v1/chat/completions")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "X-Title": settings.get("site_title", "Bang Tin Su Kien"),
    }
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_instruction},
            {"role": "user", "content": prompt},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.2,
        "max_tokens": max_output_tokens,
    }

    last_err: Exception | None = None
    for attempt in range(tracker.max_retries + 1):
        if not tracker.can_call_openrouter():
            raise RuntimeError("OpenRouter per-run call cap reached")
        try:
            tracker.calls["openrouter"] += 1
            data = _http_post_json(url, headers, body, tracker.timeout)
            actual_model = data.get("model") or model
            choices = data.get("choices") or []
            if not choices:
                raise RuntimeError("OpenRouter returned no choices")
            content = choices[0].get("message", {}).get("content", "")
            parsed = extract_json_payload(content)
            if actual_model not in tracker.models_used:
                tracker.models_used.append(actual_model)
            return parsed, str(actual_model)
        except Exception as exc:
            last_err = exc
            if attempt < tracker.max_retries and tracker.can_call_openrouter():
                time.sleep(2.0 * (attempt + 1))

    raise RuntimeError(redact_secrets(f"OpenRouter failed: {last_err}"))


def call_llm_with_fallback(
    prompt: str,
    system_instruction: str,
    settings: dict[str, Any],
    tracker: LLMUsageTracker,
    max_output_tokens: int = 4096,
    gemini_fn: Any = None,
    openrouter_fn: Any = None,
) -> tuple[Any, str]:
    """Call Gemini primary; fall back to OpenRouter ONLY if Gemini fails or returns invalid JSON."""
    g_fn = gemini_fn or _call_gemini_json
    o_fn = openrouter_fn or _call_openrouter_json

    try:
        return g_fn(prompt, system_instruction, settings, tracker, max_output_tokens)
    except Exception as g_exc:
        tracker.errors.append(redact_secrets(str(g_exc)))
        if not tracker.can_call_openrouter():
            raise RuntimeError(f"Primary failed and OpenRouter cap reached: {g_exc}") from g_exc
        try:
            return o_fn(prompt, system_instruction, settings, tracker, max_output_tokens)
        except Exception as o_exc:
            tracker.errors.append(redact_secrets(str(o_exc)))
            raise RuntimeError(f"Both Gemini and OpenRouter failed: {g_exc} | {o_exc}") from o_exc


def arbitrate_ambiguous_pairs(
    ambiguous_pairs: list[dict[str, Any]],
    settings: dict[str, Any],
    tracker: LLMUsageTracker,
    llm_caller: Any = None,
) -> dict[str, dict[str, Any]]:
    """LLM Call #1 (optional): Batch arbitration for similarity pairs in [low, high) band."""
    if not ambiguous_pairs:
        return {}

    caller = llm_caller or call_llm_with_fallback
    items_payload = []
    for p in ambiguous_pairs[:20]:
        cl = p["cluster"]
        evt = p["event"]
        items_payload.append(
            {
                "pair_id": p["pair_id"],
                "existing_event": {
                    "headline": evt.get("headline", ""),
                    "summary": evt.get("summary", ""),
                    "last_updated_at": evt.get("last_updated_at", ""),
                },
                "new_cluster": {
                    "titles": [a.get("title", "") for a in cl["articles"][:3]],
                    "snippet": " | ".join(a.get("summary", "")[:220] for a in cl["articles"][:2]),
                },
            }
        )

    sys_inst = (
        "Bạn là biên tập viên tin tức chính xác. Hãy phân xử các cặp tin sau bằng JSON hợp lệ. "
        "Chỉ trả về JSON object có khóa 'decisions' là mảng các object: "
        "{pair_id, same_event (boolean), has_new_development (boolean), reason (1 câu ngắn)}."
    )
    prompt = json.dumps({"pairs": items_payload}, ensure_ascii=False)
    data, _ = caller(prompt, sys_inst, settings, tracker, 2048)

    results: dict[str, dict[str, Any]] = {}
    decisions = data.get("decisions") if isinstance(data, dict) else None
    if isinstance(decisions, list):
        for d in decisions:
            if isinstance(d, dict) and isinstance(d.get("pair_id"), str):
                results[d["pair_id"]] = {
                    "same_event": bool(d.get("same_event", False)),
                    "has_new_development": bool(d.get("has_new_development", False)),
                    "reason": str(d.get("reason", ""))[:180],
                }
    return results


def rank_candidates_llm(
    candidates: list[dict[str, Any]],
    settings: dict[str, Any],
    tracker: LLMUsageTracker,
    llm_caller: Any = None,
) -> dict[str, dict[str, Any]]:
    """LLM Call #2: Discrete 1..5 scoring across importance, freshness, impact + quality flags."""
    if not candidates:
        return {}

    caller = llm_caller or call_llm_with_fallback
    limit = int(settings.get("max_clusters_for_ranking", 25))
    topics = settings.get("topics", [])

    payload_items = []
    for c in candidates[:limit]:
        arts = c.get("articles", [])
        payload_items.append(
            {
                "candidate_id": c["candidate_id"],
                "topic_hint": c.get("topic_hint", "Quốc tế"),
                "source_count": len(arts),
                "tiers": list({a.get("tier", "quality") for a in arts}),
                "titles": [a.get("title", "") for a in arts[:3]],
                "snippets": [a.get("summary", "")[:240] for a in arts[:2]],
            }
        )

    sys_inst = (
        "Bạn là biên tập viên đánh giá tin tức. Với mỗi candidate, hãy chấm điểm rời rạc từ 1 đến 5 "
        "(KHÔNG chấm 0-100) cho: importance, freshness, impact; kèm 1 câu reason ngắn, chọn 1 topic "
        f"thuộc danh sách {json.dumps(topics, ensure_ascii=False)}, và gắn cờ boolean is_promotional, is_clickbait, lacks_facts. "
        "Chỉ trả về JSON object có khóa 'rankings' là mảng các object: "
        "{candidate_id, topic, importance, freshness, impact, reason, is_promotional, is_clickbait, lacks_facts}."
    )
    prompt = json.dumps({"candidates": payload_items}, ensure_ascii=False)
    data, _ = caller(prompt, sys_inst, settings, tracker, 3500)

    out: dict[str, dict[str, Any]] = {}
    items = data.get("rankings") if isinstance(data, dict) else None
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("candidate_id"), str):
                out[item["candidate_id"]] = item
    return out


def edit_events_digest_llm(
    selected: list[dict[str, Any]],
    settings: dict[str, Any],
    tracker: LLMUsageTracker,
    correction_notes: dict[str, list[str]] | None = None,
    llm_caller: Any = None,
) -> tuple[dict[str, dict[str, Any]], str]:
    """LLM Call #3: Single batched Vietnamese editorial synthesis for all selected events."""
    if not selected:
        return {}, ""

    caller = llm_caller or call_llm_with_fallback
    detail_top_n = int(settings.get("detail_top_n", 2))
    topics = settings.get("topics", [])

    items_for_prompt = []
    for idx, cand in enumerate(selected):
        allow_detail = idx < detail_top_n and cand.get("content_basis") == "full_article"
        arts = cand.get("articles", [])
        entry: dict[str, Any] = {
            "candidate_id": cand["candidate_id"],
            "mode": "update" if cand.get("existing_event") else "new",
            "topic": cand.get("topic", "Quốc tế"),
            "allow_detail": allow_detail,
            "content_basis": cand.get("content_basis", "rss_description"),
            "sources_input": [
                {
                    "name": a.get("source_name"),
                    "tier": a.get("tier"),
                    "title": a.get("title"),
                    "summary": a.get("summary", "")[:500],
                }
                for a in arts[:4]
            ],
            "full_article_excerpt": (cand.get("extracted_text") or "")[:3200],
        }
        if cand.get("existing_event"):
            entry["previous_summary"] = cand["existing_event"].get("summary", "")
            entry["previous_headline"] = cand["existing_event"].get("headline", "")
        if correction_notes and cand["candidate_id"] in correction_notes:
            entry["verification_errors_to_fix"] = correction_notes[cand["candidate_id"]]
        items_for_prompt.append(entry)

    sys_inst = (
        "Bạn là biên tập viên bản tin tiếng Việt chuẩn mực, trung lập. "
        "QUY TẮC BẮT BUỘC:\n"
        "1) CHỈ dùng thông tin có trong dữ liệu đầu vào; tuyệt đối KHÔNG bịa hoặc thêm số liệu/tên riêng/sự kiện ngoài nguồn.\n"
        "2) Giữ nguyên chính xác mọi con số, phần trăm, ngày tháng, tên người, tên tổ chức.\n"
        "3) Phân biệt rõ dữ kiện nguồn, nhận định tác giả và phần giải thích ('why_it_matters'). Nếu chưa xác minh chéo, diễn đạt thận trọng.\n"
        "4) Văn phong tiếng Việt tự nhiên, ngắn gọn, không giật gân, không quảng cáo.\n"
        f"5) 'topic' phải thuộc {json.dumps(topics, ensure_ascii=False)}.\n"
        "6) Chỉ viết 'detail' (object gồm summary 3-5 câu, key_points đúng 3 gạch đầu dòng ngắn, why_it_matters 1-2 câu) khi allow_detail=true; nếu allow_detail=false thì đặt detail=null.\n"
        "7) Nếu mode='update', viết thêm 'update_note' (1-2 câu chỉ nêu diễn biến mới so với previous_summary).\n"
        "Trả về DUY NHẤT JSON object có khóa 'events' là mảng các object: "
        "{candidate_id, topic, headline, summary, detail, update_note, caveats}."
    )
    prompt = json.dumps({"events_to_edit": items_for_prompt}, ensure_ascii=False)
    data, model_used = caller(prompt, sys_inst, settings, tracker, 4096)

    edited_map: dict[str, dict[str, Any]] = {}
    items = data.get("events") if isinstance(data, dict) else None
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("candidate_id"), str):
                edited_map[item["candidate_id"]] = item
    return edited_map, model_used
