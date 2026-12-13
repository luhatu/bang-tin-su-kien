"""Atomic JSON persistence, secret redaction, retention pruning, and history snapshots."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore

VN_FALLBACK_TZ = timezone(timedelta(hours=7), name="Asia/Ho_Chi_Minh")


def get_vn_tz() -> timezone:
    if ZoneInfo is not None:
        try:
            return ZoneInfo("Asia/Ho_Chi_Minh")  # type: ignore[return-value]
        except Exception:
            pass
    return VN_FALLBACK_TZ


def now_vn() -> datetime:
    return datetime.now(tz=get_vn_tz())


def format_iso_vn(dt: datetime | None = None) -> str:
    target = dt or now_vn()
    if target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    return target.astimezone(get_vn_tz()).isoformat(timespec="seconds")


def redact_secrets(text: str, extra_secrets: list[str] | None = None) -> str:
    """Remove API keys or bearer tokens from logs and error messages."""
    if not text:
        return ""
    cleaned = str(text)
    env_keys = ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "GUARDIAN_API_KEY")
    candidates: list[str] = list(extra_secrets or [])
    for key_name in env_keys:
        val = os.environ.get(key_name, "").strip()
        if val:
            candidates.append(val)
    for secret in candidates:
        if len(secret) >= 6:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = re.sub(r"(api[-_]?key=)[^&\s]+", r"\1[REDACTED]", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]+", r"\1[REDACTED]", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"AIza[0-9A-Za-z\-_]{20,}", "[REDACTED]", cleaned)
    cleaned = re.sub(r"sk-or-v1-[0-9A-Za-z\-_]{16,}", "[REDACTED]", cleaned)
    return cleaned


def read_json_safe(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json_atomic(path: Path, payload: Any) -> bool:
    """Write JSON atomically via temp file + fsync + os.replace. Returns True if file content changed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

    if path.exists():
        try:
            existing = path.read_text(encoding="utf-8")
            if existing == serialized:
                return False
        except OSError:
            pass

    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(serialized)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return True


def _parse_iso_dt(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def prune_seen_cache(seen_data: dict[str, Any], retention_days: int, ref_now: datetime | None = None) -> dict[str, Any]:
    """Drop cached article records and orphaned event vectors older than retention_days."""
    now_dt = ref_now or now_vn()
    cutoff = now_dt - timedelta(days=retention_days)

    articles = seen_data.get("articles", {})
    if not isinstance(articles, dict):
        articles = {}

    kept_articles: dict[str, Any] = {}
    for key, rec in articles.items():
        if not isinstance(rec, dict):
            continue
        dt = _parse_iso_dt(rec.get("first_seen"))
        if dt is None or dt >= cutoff:
            kept_articles[key] = rec

    event_vectors = seen_data.get("event_vectors", {})
    if not isinstance(event_vectors, dict):
        event_vectors = {}
    kept_vectors: dict[str, Any] = {}
    for evt_id, vec_rec in event_vectors.items():
        if isinstance(vec_rec, dict):
            dt = _parse_iso_dt(vec_rec.get("updated_at"))
            if dt is None or dt >= cutoff:
                kept_vectors[evt_id] = vec_rec

    return {
        "updated_at": format_iso_vn(now_dt),
        "articles": kept_articles,
        "event_vectors": kept_vectors,
    }


def prune_events(events: list[dict[str, Any]], retention_days: int, ref_now: datetime | None = None) -> list[dict[str, Any]]:
    now_dt = ref_now or now_vn()
    cutoff = now_dt - timedelta(days=retention_days)
    kept: list[dict[str, Any]] = []
    for evt in events:
        if not isinstance(evt, dict):
            continue
        dt = _parse_iso_dt(evt.get("last_updated_at")) or _parse_iso_dt(evt.get("first_seen_at"))
        if dt is None or dt >= cutoff:
            kept.append(evt)
    return kept


def write_daily_history(
    history_dir: Path,
    events_payload: dict[str, Any],
    display_window_hours: int = 48,
    ref_now: datetime | None = None,
) -> Path:
    """Save or update today's snapshot (Asia/Ho_Chi_Minh date) and maintain history/index.json."""
    now_dt = ref_now or now_vn()
    vn_date = now_dt.astimezone(get_vn_tz()).strftime("%Y-%m-%d")
    history_dir.mkdir(parents=True, exist_ok=True)
    snapshot_path = history_dir / f"{vn_date}.json"

    cutoff = now_dt - timedelta(hours=display_window_hours)
    day_events: list[dict[str, Any]] = []
    for evt in events_payload.get("events", []):
        dt = _parse_iso_dt(evt.get("last_updated_at")) or _parse_iso_dt(evt.get("first_seen_at"))
        if dt is None or dt >= cutoff:
            day_events.append(evt)

    snapshot_data = {
        "schema_version": 2,
        "date": vn_date,
        "generated_at": events_payload.get("generated_at", format_iso_vn(now_dt)),
        "last_run_status": events_payload.get("last_run_status", "published"),
        "is_sample": False,
        "events": day_events,
        "also_noted": events_payload.get("also_noted", []),
    }

    existing = read_json_safe(snapshot_path, None)
    if (
        isinstance(existing, dict)
        and existing.get("events") == snapshot_data["events"]
        and existing.get("also_noted") == snapshot_data["also_noted"]
        and existing.get("last_run_status") == snapshot_data["last_run_status"]
    ):
        pass
    else:
        write_json_atomic(snapshot_path, snapshot_data)

    dates = sorted(
        [
            p.stem
            for p in history_dir.glob("*.json")
            if p.name != "index.json" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem)
        ],
        reverse=True,
    )
    write_json_atomic(history_dir / "index.json", {"dates": dates})
    return snapshot_path


def validate_events_payload(payload: dict[str, Any]) -> bool:
    """Validate events.json structure (schema v2) before atomic commit."""
    if not isinstance(payload, dict):
        return False
    if payload.get("last_run_status") not in ("not_run", "published", "no_change", "failed"):
        return False
    gen_at = payload.get("generated_at")
    if gen_at is not None and not isinstance(gen_at, str):
        return False
    events = payload.get("events")
    if not isinstance(events, list):
        return False
    also_noted = payload.get("also_noted", [])
    if not isinstance(also_noted, list):
        return False
    required_keys = {"id", "topic", "headline", "summary", "score", "confidence", "sources", "status", "first_seen_at", "last_updated_at"}
    for evt in events:
        if not isinstance(evt, dict):
            return False
        if not required_keys.issubset(evt.keys()):
            return False
        if not isinstance(evt.get("sources"), list) or not evt["sources"]:
            return False
    return True
