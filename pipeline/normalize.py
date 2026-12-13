"""URL normalization, timestamp parsing, text sanitization, prefiltering, and syndication detection."""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pipeline.store import get_vn_tz

TRACKING_PARAMS_EXACT = {
    "fbclid",
    "gclid",
    "dclid",
    "yclid",
    "mc_cid",
    "mc_eid",
    "ref",
    "referrer",
    "source",
    "src",
    "spm",
    "cmpid",
    "guccounter",
    "guce_referrer",
    "guce_referrer_sig",
    "ns_mchannel",
    "ns_source",
    "ns_campaign",
    "ns_linkname",
    "ns_fee",
    "ocid",
    "ito",
    "at_medium",
    "at_campaign",
}

PROMO_PATTERNS = [
    re.compile(r"\b(khuyến mãi|giảm giá|mã giảm giá|deal sốc|voucher|flash sale|mua ngay)\b", re.IGNORECASE),
    re.compile(r"\b(sponsored|advertisement|partner content|paid post|promo code|black friday deal|cyber monday)\b", re.IGNORECASE),
    re.compile(r"^\s*\[(?:qc|quảng cáo|tài trợ|ad|sponsored)\]", re.IGNORECASE),
]

WIRE_AGENCIES = [
    ("Reuters", re.compile(r"\bReuters\b", re.IGNORECASE)),
    ("AP", re.compile(r"\b(?:Associated Press|AP News|\(AP\)|Theo AP)\b", re.IGNORECASE)),
    ("AFP", re.compile(r"\bAFP\b", re.IGNORECASE)),
    ("TTXVN", re.compile(r"\b(?:TTXVN|Thông tấn xã Việt Nam)\b", re.IGNORECASE)),
    ("Bloomberg", re.compile(r"\bBloomberg\b", re.IGNORECASE)),
    ("PA Media", re.compile(r"\bPA Media\b", re.IGNORECASE)),
]


def normalize_url(raw_url: str) -> str:
    """Normalize URL: lowercase scheme/host, strip tracking params and fragments, sort query params."""
    if not raw_url or not isinstance(raw_url, str):
        return ""
    candidate = raw_url.strip()
    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""

    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    if netloc.endswith(":80") and scheme == "http":
        netloc = netloc[:-3]
    elif netloc.endswith(":443") and scheme == "https":
        netloc = netloc[:-4]

    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    if path != "/" and path.endswith("/"):
        path = path[:-1]

    filtered_params = []
    for k, v in parse_qsl(parsed.query, keep_blank_values=False):
        kl = k.lower()
        if kl.startswith("utm_") or kl in TRACKING_PARAMS_EXACT:
            continue
        filtered_params.append((k, v))
    filtered_params.sort(key=lambda pair: (pair[0], pair[1]))
    query = urlencode(filtered_params)

    return urlunparse((scheme, netloc, path, "", query, ""))


def url_hash(url: str) -> str:
    norm = normalize_url(url) or url.strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]


def clean_text(raw: str | None) -> str:
    """Strip HTML tags, unescape entities, normalize whitespace and Unicode NFC."""
    if not raw or not isinstance(raw, str):
        return ""
    text = re.sub(r"<script[^>]*>.*?</script>", " ", raw, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<style[^>]*>.*?</style>", " ", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = unicodedata.normalize("NFC", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def parse_datetime(raw: str | int | float | None) -> datetime | None:
    """Parse RFC-2822, ISO-8601, or Unix timestamp into timezone-aware VN datetime. Returns None if invalid."""
    if raw is None or raw == "":
        return None
    vn_tz = get_vn_tz()

    if isinstance(raw, (int, float)):
        try:
            return datetime.fromtimestamp(float(raw), tz=timezone.utc).astimezone(vn_tz)
        except (ValueError, OSError, OverflowError):
            return None

    text = str(raw).strip()
    if not text:
        return None

    # ISO-8601
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(vn_tz)
    except ValueError:
        pass

    # RFC 2822 (RSS pubDate)
    try:
        dt = parsedate_to_datetime(text)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(vn_tz)
    except (TypeError, ValueError):
        pass

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%d/%m/%Y %H:%M"):
        try:
            dt = datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            return dt.astimezone(vn_tz)
        except ValueError:
            continue

    return None


def is_promotional_or_low_quality(title: str, summary: str, url: str = "") -> bool:
    """Lightweight heuristic filter (Step C) for ads, deals, and empty headlines."""
    clean_title = clean_text(title)
    if len(clean_title) < 12:
        return True
    combined = f"{clean_title} {clean_text(summary)}"
    for pattern in PROMO_PATTERNS:
        if pattern.search(combined):
            return True
    if "/sponsored/" in url.lower() or "/deals/" in url.lower():
        return True
    return False


def detect_wire_syndication(title: str, summary: str, body: str = "") -> str | None:
    """Detect explicit wire-service attribution in article text."""
    snippet = f"{title} {summary} {body[:500]}"
    for agency, pat in WIRE_AGENCIES:
        if pat.search(snippet):
            return agency
    return None


def text_tokens(text: str) -> list[str]:
    lowered = unicodedata.normalize("NFC", text.lower())
    return re.findall(r"[0-9a-zàáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]+", lowered)


def text_shingles(text: str, k: int = 4) -> set[str]:
    tokens = text_tokens(text)
    if not tokens:
        return set()
    if len(tokens) < k:
        return {" ".join(tokens)}
    return {" ".join(tokens[i : i + k]) for i in range(len(tokens) - k + 1)}


def jaccard_similarity(set_a: set[str], set_b: set[str]) -> float:
    if not set_a or not set_b:
        return 0.0
    union = len(set_a | set_b)
    if union == 0:
        return 0.0
    return len(set_a & set_b) / union


def extract_numbers_and_entities(text: str) -> set[str]:
    """Extract normalized numeric tokens and capitalized multi-letter proper terms for lexical fallback."""
    tokens: set[str] = set()
    for m in re.findall(r"\b\d+(?:[.,]\d+)?%?\b", text):
        tokens.add(m.replace(",", "."))
    for m in re.findall(r"\b[A-ZÀÁÂÃÈÉÊÌÍÒÓÔÕÙÚĂĐĨŨƠƯ][a-zàáâãèéêìíòóôõùúăđĩũơưA-Z0-9\-]{2,}\b", text):
        tokens.add(m.lower())
    return tokens


def lexical_similarity(text_a: str, text_b: str) -> float:
    """Degraded-mode fallback similarity using token Jaccard + number/entity overlap."""
    toks_a = set(text_tokens(text_a))
    toks_b = set(text_tokens(text_b))
    tok_sim = jaccard_similarity(toks_a, toks_b)
    ent_a = extract_numbers_and_entities(text_a)
    ent_b = extract_numbers_and_entities(text_b)
    ent_sim = jaccard_similarity(ent_a, ent_b)
    return 0.65 * tok_sim + 0.35 * ent_sim
