"""Build clean release archive downloads/bang-tin-su-kien.zip with strict exclusions and secret scanning."""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path

EXCLUDED_DIRS = {
    ".git",
    ".aistudio",
    "node_modules",
    "dist",
    "__pycache__",
    ".pytest_cache",
    ".venv",
    "venv",
    "downloads",
    "public",
    "src",
}

EXCLUDED_FILES_AT_ROOT = {
    "package.json",
    "package-lock.json",
    "bun.lock",
    "tsconfig.json",
    "vite.config.ts",
    "metadata.json",
}

EXCLUDED_REL_PATHS = {
    "data/cache/seen.json",
}

EXCLUDED_SUFFIXES = (".pyc", ".pyo", ".tmp", ".DS_Store")

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Google/Gemini API key", re.compile(r"AIza[0-9A-Za-z\-_]{20,}")),
    ("OpenRouter API key", re.compile(r"sk-or-v1-[0-9A-Za-z\-_]{16,}")),
    ("GitHub personal access token", re.compile(r"(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("Private key block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    (
        "Hardcoded secret assignment",
        re.compile(
            r"(?i)(GEMINI_API_KEY|OPENROUTER_API_KEY|GUARDIAN_API_KEY)\s*=\s*['\"]?([A-Za-z0-9_\-\.]{12,})['\"]?"
        ),
    ),
)

SAFE_PLACEHOLDER_VALUES = {
    "MY_GEMINI_API_KEY",
    "MY_APP_URL",
    "YOUR_GEMINI_API_KEY",
    "YOUR_API_KEY",
    "REDACTED",
}


def _is_excluded(rel_path: Path) -> bool:
    rel_posix = rel_path.as_posix()
    parts = rel_path.parts
    if any(part in EXCLUDED_DIRS for part in parts):
        return True
    if rel_posix in EXCLUDED_REL_PATHS:
        return True
    name = rel_path.name
    if len(parts) == 1 and name in EXCLUDED_FILES_AT_ROOT:
        return True
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return True
    if name == ".DS_Store" or name.endswith(EXCLUDED_SUFFIXES):
        return True
    return False


def collect_package_files(root_dir: Path) -> list[Path]:
    """Collect clean repository files while strictly excluding secrets, caches, git, and build dirs."""
    root = root_dir.resolve()
    collected: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if _is_excluded(rel):
            continue
        collected.append(path)
    return collected


def scan_for_secrets(files: list[Path], root_dir: Path) -> list[str]:
    """Inspect all staged text files and return human-readable findings if any secret pattern matches."""
    root = root_dir.resolve()
    findings: list[str] = []
    for path in files:
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            findings.append(f"{path.relative_to(root).as_posix()}: cannot read file ({exc})")
            continue
        rel_str = path.relative_to(root).as_posix()
        for label, pattern in SECRET_PATTERNS:
            for match in pattern.finditer(content):
                if label == "Hardcoded secret assignment":
                    val = match.group(2)
                    if val in SAFE_PLACEHOLDER_VALUES or val.lower().startswith(("example", "sample", "test_")):
                        continue
                line_no = content.count("\n", 0, match.start()) + 1
                findings.append(f"{rel_str}:{line_no} matched {label}")
                break
    return findings


def build_release_zip(root_dir: Path, output_path: Path | None = None) -> tuple[Path, int]:
    """Validate for secrets and write clean ZIP atomically."""
    root = root_dir.resolve()
    target = (output_path or (root / "downloads" / "bang-tin-su-kien.zip")).resolve()
    files = collect_package_files(root)
    if not files:
        raise RuntimeError("No eligible files found to package.")

    findings = scan_for_secrets(files, root)
    if findings:
        joined = "; ".join(findings[:5])
        raise RuntimeError(f"Secret scan blocked ZIP build: {joined}")

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for file_path in files:
                arcname = file_path.relative_to(root).as_posix()
                zf.write(file_path, arcname=arcname)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return target, len(files)


def main() -> int:
    parser = argparse.ArgumentParser(description="Đóng gói mã nguồn sạch cho Bảng Tin Sự Kiện")
    parser.add_argument("--root", default=".", help="Thư mục gốc repository")
    parser.add_argument("--output", default=None, help="Đường dẫn file .zip đầu ra")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    out = Path(args.output).resolve() if args.output else None
    try:
        zip_path, count = build_release_zip(root, out)
        print(f"Created {zip_path} ({count} files, secret scan passed)")
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
