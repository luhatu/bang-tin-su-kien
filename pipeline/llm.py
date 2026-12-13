"""LLM integration (Gemini primary + fallback + OpenRouter backup), startup probe, quota guardrails, and schema v2 prompts."""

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
    """Tracks per-provider call counts and enforces both max_llm_calls_per_run (<=3) and OpenRouter caps."""

    def __init__(self, settings: dict[str, Any]) -> None:
        self.max_logical_calls = int(settings.get("max_llm_calls_per_run", 3))
        self.openrouter_max_calls = int(settings.get("openrouter_max_calls_per_run", 4))
        self.max_retries = int(settings.get("max_retries_per_provider", 2))
        self.timeout = int(settings.get("llm_timeout_seconds", 45))
        self.logical_calls = 0
        self.calls = {"gemini": 0, "openrouter": 0}
        self.models_used: list[str] = []
        self.active_gemini_text_model: str | None = None
        self.errors: list[str] = []

    def can_call_openrouter(self) -> bool:
        return self.calls["openrouter"] < self.openrouter_max_calls

    def consume_logical_slot(self, step_name: str) -> None:
        if self.logical_calls >= self.max_logical_calls:
            raise RuntimeError(f"LLM logical call cap ({self.max_logical_calls}) reached before {step_name}")
        self.logical_calls += 1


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


def probe_text_models_startup(
    settings: dict[str, Any],
    probe_fn: Any = None,
) -> tuple[str | None, str | None, list[str]]:
    """
    Verify text generation model availability on startup before heavy work.
    Checks Gemini text_primary -> text_gemini_fallback -> OpenRouter fallback availability.
    Returns (provider_kind, selected_model, warnings). provider_kind in {'gemini', 'openrouter', None}.
    """
    models_cfg = settings.get("models", {})
    primary = models_cfg.get("text_primary", "gemini-4-hydrogen")
    gemini_fb = models_cfg.get("text_gemini_fallback", "gemini-3.5-flash-lite")
    or_fb = models_cfg.get("text_fallback", "openrouter/free")
    base = settings.get("endpoints", {}).get("gemini_base", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    timeout = min(15, int(settings.get("request_timeout_seconds", 15)))
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    or_key = os.environ.get("OPENROUTER_API_KEY", "").strip()

    warnings: list[str] = []
    if gemini_key:
        for idx, candidate in enumerate([m for m in (primary, gemini_fb) if m]):
            try:
                if probe_fn is not None:
                    probe_fn("gemini", candidate)
                else:
                    url = f"{base}/models/{candidate}:generateContent"
                    headers = {"Content-Type": "application/json", "x-goog-api-key": gemini_key}
                    body = {
                        "contents": [{"role": "user", "parts": [{"text": "Reply with OK"}]}],
                        "generationConfig": {"temperature": 0.0, "maxOutputTokens": 8},
                    }
                    data = _http_post_json(url, headers, body, timeout)
                    if not (data.get("candidates") or []):
                        raise RuntimeError("Empty candidates on startup probe")
                if idx > 0:
                    warnings.append(f"Primary text model '{primary}' unavailable; switched to Gemini fallback '{candidate}'")
                return "gemini", candidate, warnings
            except Exception as exc:
                warnings.append(redact_secrets(f"Startup probe failed for Gemini '{candidate}': {exc}"))
    else:
        warnings.append("Missing GEMINI_API_KEY")

    if or_key and or_fb:
        try:
            if probe_fn is not None:
                probe_fn("openrouter", or_fb)
            else:
                or_url = settings.get("endpoints", {}).get("openrouter_chat", "https://openrouter.ai/api/v1/chat/completions")
                headers = {"Content-Type": "application/json", "Authorization": f"Bearer {or_key}"}
                body = {
                    "model": or_fb,
                    "messages": [{"role": "user", "content": "OK"}],
                    "max_tokens": 8,
                }
                data = _http_post_json(or_url, headers, body, timeout)
                if not (data.get("choices") or []):
                    raise RuntimeError("Empty OpenRouter choices on startup probe")
            warnings.append(f"Switched primary text provider to OpenRouter fallback '{or_fb}'")
            return "openrouter", or_fb, warnings
        except Exception as exc:
            warnings.append(redact_secrets(f"Startup probe failed for OpenRouter '{or_fb}': {exc}"))
    elif not or_key:
        warnings.append("OPENROUTER_API_KEY not configured for fallback")

    return None, None, warnings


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

    model = tracker.active_gemini_text_model or settings.get("models", {}).get("text_primary", "gemini-4-hydrogen")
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

    raise RuntimeError(redact_secrets(f"Gemini ({model}) failed: {last_err}"))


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
                tracker.models_used.append(str(actual_model))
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
    prefer_openrouter: bool = False,
) -> tuple[Any, str]:
    """Call Gemini primary; fall back to OpenRouter ONLY if Gemini fails or startup switched provider."""
    g_fn = gemini_fn or _call_gemini_json
    o_fn = openrouter_fn or _call_openrouter_json

    if prefer_openrouter:
        return o_fn(prompt, system_instruction, settings, tracker, max_output_tokens)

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
    prefer_openrouter: bool = False,
) -> dict[str, dict[str, Any]]:
    """LLM Call #1 (optional): Batch arbitration for similarity pairs in [low, high) band."""
    if not ambiguous_pairs:
        return {}

    tracker.consume_logical_slot("arbitration")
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
    data, _ = caller(prompt, sys_inst, settings, tracker, 2048, prefer_openrouter=prefer_openrouter)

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
    prefer_openrouter: bool = False,
) -> dict[str, dict[str, Any]]:
    """LLM Call #2: Discrete 1..5 scoring across importance, freshness, impact + quality flags."""
    if not candidates:
        return {}

    tracker.consume_logical_slot("ranking")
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
    data, _ = caller(prompt, sys_inst, settings, tracker, 3500, prefer_openrouter=prefer_openrouter)

    out: dict[str, dict[str, Any]] = {}
    items = data.get("rankings") if isinstance(data, dict) else None
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("candidate_id"), str):
                out[item["candidate_id"]] = item
    return out


def _build_edit_prompt_items(
    selected: list[dict[str, Any]],
    detail_top_n: int,
    excerpt_limit: int,
) -> list[dict[str, Any]]:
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
                    "url": a.get("url"),
                    "tier": a.get("tier"),
                    "title": a.get("title"),
                    "summary": a.get("summary", "")[:450],
                }
                for a in arts[:4]
            ],
            "full_article_excerpt": (cand.get("extracted_text") or "")[:excerpt_limit] if allow_detail else "",
        }
        if cand.get("existing_event"):
            entry["previous_summary"] = cand["existing_event"].get("summary", "")
            entry["previous_headline"] = cand["existing_event"].get("headline", "")
        items_for_prompt.append(entry)
    return items_for_prompt


def edit_events_digest_llm(
    selected: list[dict[str, Any]],
    settings: dict[str, Any],
    tracker: LLMUsageTracker,
    llm_caller: Any = None,
    prefer_openrouter: bool = False,
) -> tuple[dict[str, dict[str, Any]], str]:
    """
    LLM Call #3: Single batched Vietnamese editorial synthesis for all selected events (schema v2).
    If prompt exceeds max_edit_prompt_chars, reduces detail_top_n / excerpt instead of making extra LLM calls.
    """
    if not selected:
        return {}, ""

    tracker.consume_logical_slot("editing")
    caller = llm_caller or call_llm_with_fallback
    detail_top_n = int(settings.get("detail_top_n", 2))
    max_prompt_chars = int(settings.get("max_edit_prompt_chars", 18000))
    topics = settings.get("topics", [])

    excerpt_limit = 3200
    items_for_prompt = _build_edit_prompt_items(selected, detail_top_n, excerpt_limit)
    prompt = json.dumps({"events_to_edit": items_for_prompt}, ensure_ascii=False)

    # Guardrail: shrink detail_top_n / excerpt if prompt too long instead of adding another LLM call
    while len(prompt) > max_prompt_chars and (detail_top_n > 0 or excerpt_limit > 1000):
        if detail_top_n > 1:
            detail_top_n -= 1
        elif excerpt_limit > 1400:
            excerpt_limit = 1400
        else:
            detail_top_n = 0
        items_for_prompt = _build_edit_prompt_items(selected, detail_top_n, excerpt_limit)
        prompt = json.dumps({"events_to_edit": items_for_prompt}, ensure_ascii=False)

    sys_inst = (
        "Bạn là biên tập viên bản tin tiếng Việt chuẩn mực, trung lập. "
        "QUY TẮC BẮT BUỘC:\n"
        "1) CHỈ dùng thông tin có trong văn bản đầu vào; tuyệt đối KHÔNG bịa hoặc thêm số liệu/tên riêng/sự kiện ngoài nguồn.\n"
        "2) Giữ nguyên chính xác mọi con số, phần trăm, ngày tháng, tên người, tên tổ chức.\n"
        "3) Phân biệt rõ dữ kiện nguồn, nhận định tác giả và phần giải thích ('why_it_matters'). Nếu chưa xác minh chéo, diễn đạt thận trọng.\n"
        "4) Văn phong tiếng Việt tự nhiên, ngắn gọn, không giật gân, không quảng cáo.\n"
        f"5) 'topic' phải thuộc {json.dumps(topics, ensure_ascii=False)}.\n"
        "6) Nếu allow_detail=true: trả về 'detail' (object gồm summary 3-5 câu, key_points đúng 3 ý ngắn, why_it_matters 1-2 câu), "
        "'background' (1-2 câu bối cảnh trước đó từ nguồn), 'what_to_watch' (1 câu điều cần theo dõi tiếp, hoặc null nếu nguồn không có căn cứ), "
        "và 'key_facts' (mảng 2-5 object {label, value, source_url} dùng đúng URL trong sources_input).\n"
        "7) Nếu allow_detail=false: đặt detail=null, background=null, what_to_watch=null, key_facts=null.\n"
        "8) Với mỗi nguồn trong sources_input, trả về trong mảng 'source_notes': {url, angle (1 câu nguồn nhấn mạnh điều gì), snippet (tối đa 25 từ diễn đạt lại bằng lời của bạn, không chép nguyên văn dài)}.\n"
        "9) Thêm 'corroboration_note' (1 câu ngắn mô tả nguồn nào dẫn lại nguồn nào hoặc các nguồn độc lập thật sự; đặt null nếu không rõ từ dữ liệu).\n"
        "10) Nếu mode='update', viết thêm 'update_note' (1-2 câu chỉ nêu diễn biến mới so với previous_summary).\n"
        "Trả về DUY NHẤT JSON object có khóa 'events' là mảng các object: "
        "{candidate_id, topic, headline, summary, detail, background, what_to_watch, key_facts, corroboration_note, source_notes, update_note, caveats}."
    )
    data, model_used = caller(prompt, sys_inst, settings, tracker, 4096, prefer_openrouter=prefer_openrouter)

    edited_map: dict[str, dict[str, Any]] = {}
    items = data.get("events") if isinstance(data, dict) else None
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("candidate_id"), str):
                edited_map[item["candidate_id"]] = item
    return edited_map, model_used
