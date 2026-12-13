"""Calibration tool for clustering similarity thresholds using tests/labeled_pairs.json."""

from __future__ import annotations

import argparse
import os
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.cluster import cosine_similarity
from pipeline.embed import embed_texts_gemini
from pipeline.normalize import lexical_similarity
from pipeline.store import read_json_safe


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round((pct / 100.0) * (len(sorted_vals) - 1)))))
    return sorted_vals[idx]


def _summarize(label: str, scores: list[float]) -> None:
    if not scores:
        print(f"  {label}: (no samples)")
        return
    s = sorted(scores)
    print(
        f"  {label:16s} | n={len(s):2d} | min={s[0]:.3f} | p25={_percentile(s, 25):.3f} | "
        f"median={statistics.median(s):.3f} | p75={_percentile(s, 75):.3f} | max={s[-1]:.3f}"
    )


def evaluate_thresholds(
    same_scores: list[float],
    diff_scores: list[float],
    high_thresh: float,
    low_thresh: float,
) -> dict[str, Any]:
    tp = sum(1 for x in same_scores if x >= high_thresh)
    fn = sum(1 for x in same_scores if x < low_thresh)
    fp = sum(1 for x in diff_scores if x >= high_thresh)
    tn = sum(1 for x in diff_scores if x < low_thresh)
    amb_same = sum(1 for x in same_scores if low_thresh <= x < high_thresh)
    amb_diff = sum(1 for x in diff_scores if low_thresh <= x < high_thresh)
    total_decided = tp + fn + fp + tn
    acc = (tp + tn) / total_decided if total_decided else 0.0
    return {
        "tp": tp,
        "fn": fn,
        "fp": fp,
        "tn": tn,
        "ambiguous_same": amb_same,
        "ambiguous_diff": amb_diff,
        "decided_accuracy": round(acc, 4),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Hiệu chỉnh ngưỡng tương đồng gom nhóm sự kiện")
    parser.add_argument(
        "--mode",
        choices=["auto", "semantic", "lexical"],
        default="auto",
        help="auto: dùng Gemini embedding nếu có GEMINI_API_KEY, ngược lại dùng lexical",
    )
    args = parser.parse_args()

    settings = read_json_safe(ROOT / "config" / "settings.json", {})
    pairs_doc = read_json_safe(ROOT / "tests" / "labeled_pairs.json", {"pairs": []})
    pairs = pairs_doc.get("pairs", [])
    if not pairs:
        print("Không tìm thấy cặp dữ liệu trong tests/labeled_pairs.json")
        return 1

    mode = args.mode
    if mode == "auto":
        mode = "semantic" if os.environ.get("GEMINI_API_KEY", "").strip() else "lexical"

    same_scores: list[float] = []
    diff_scores: list[float] = []

    if mode == "semantic":
        texts: list[str] = []
        for p in pairs:
            texts.append(f"{p['article_a']['title']}\n{p['article_a']['summary']}")
            texts.append(f"{p['article_b']['title']}\n{p['article_b']['summary']}")
        vectors = embed_texts_gemini(texts, settings)
        for idx, p in enumerate(pairs):
            sim = cosine_similarity(vectors[idx * 2], vectors[idx * 2 + 1])
            if p["label"] == "same_event":
                same_scores.append(sim)
            else:
                diff_scores.append(sim)
    else:
        for p in pairs:
            ta = f"{p['article_a']['title']} {p['article_a']['summary']}"
            tb = f"{p['article_b']['title']} {p['article_b']['summary']}"
            sim = lexical_similarity(ta, tb)
            if p["label"] == "same_event":
                same_scores.append(sim)
            else:
                diff_scores.append(sim)

    high_t = float(settings.get("similarity_same_event", 0.80))
    low_t = float(settings.get("similarity_ambiguous_low", 0.70))

    print(f"=== PHÂN BỐ ĐỘ TƯƠNG ĐỒNG (mode={mode}, pairs={len(pairs)}) ===")
    _summarize("same_event", same_scores)
    _summarize("different_event", diff_scores)

    if mode == "semantic":
        metrics = evaluate_thresholds(same_scores, diff_scores, high_t, low_t)
        print(f"\nNgưỡng hiện tại trong settings.json: high={high_t:.2f}, low={low_t:.2f}")
        print(
            f"  Chắc chắn đúng (TP={metrics['tp']}, TN={metrics['tn']}) | "
            f"Sai (FP={metrics['fp']}, FN={metrics['fn']}) | "
            f"Vùng lưng chừng (same={metrics['ambiguous_same']}, diff={metrics['ambiguous_diff']})"
        )
        print(f"  Độ chính xác vùng quyết định trực tiếp: {metrics['decided_accuracy'] * 100:.1f}%")

        # Suggest simple threshold window from distributions
        if same_scores and diff_scores:
            sug_low = round(max(_percentile(diff_scores, 85), min(same_scores)) - 0.01, 2)
            sug_high = round(max(sug_low + 0.08, _percentile(diff_scores, 95) + 0.03), 2)
            print(f"  Gợi ý tham khảo: similarity_ambiguous_low={sug_low:.2f}, similarity_same_event={min(0.92, sug_high):.2f}")
    else:
        print("\nLưu ý: Đang chạy ở chế độ lexical (thiếu GEMINI_API_KEY). Hãy đặt GEMINI_API_KEY để hiệu chỉnh ngưỡng semantic thật.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
