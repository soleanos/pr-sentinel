"""Utilities for diff parsing, line-number annotation, file filtering, and markers."""

from __future__ import annotations

import fnmatch
import re
from pathlib import PurePosixPath

SUMMARY_MARKER = "<!-- pr-sentinel-review -->"
SHA_MARKER_PREFIX = "<!-- pr-sentinel-sha:"
_SHA_MARKER_RE = re.compile(r"<!--\s*pr-sentinel-sha:([0-9a-fA-F]{6,64})\s*-->")
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")

DEFAULT_IGNORE_PATTERNS: tuple[str, ...] = (
    "uv.lock",
    "poetry.lock",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "Cargo.lock",
    "go.sum",
    "*.min.js",
    "*.min.css",
    "*.map",
    "dist/**",
    "build/**",
    "node_modules/**",
    ".venv/**",
    "*.png",
    "*.jpg",
    "*.jpeg",
    "*.gif",
    "*.ico",
    "*.svg",
    "*.pdf",
    "*.woff",
    "*.woff2",
    "*.zip",
)


def should_ignore_file(filename: str, extra_patterns: list[str] | None = None) -> bool:
    """Return True if filename matches default or custom ignore glob patterns."""
    normalized = filename.replace("\\", "/").lstrip("./")
    posix = PurePosixPath(normalized)
    patterns = list(DEFAULT_IGNORE_PATTERNS) + list(extra_patterns or [])
    for pattern in patterns:
        clean_pat = pattern.replace("\\", "/").lstrip("./")
        if fnmatch.fnmatch(normalized, clean_pat) or fnmatch.fnmatch(posix.name, clean_pat):
            return True
        if clean_pat.endswith("/**") and normalized.startswith(clean_pat[:-2]):
            return True
    return False


def annotate_patch_with_line_numbers(
    patch: str, max_lines: int = 400
) -> tuple[str, set[int]]:
    """Annotate unified diff lines with exact new-file line numbers ([L<n>]).

    Returns:
        A tuple of (annotated_patch, valid_right_lines), where valid_right_lines
        contains every new-file line number present in the diff (valid for GitHub
        inline review comments with side="RIGHT").
    """
    if not patch:
        return "", set()

    annotated: list[str] = []
    valid_right_lines: set[int] = set()
    old_line = 0
    new_line = 0
    lines = patch.splitlines()

    for idx, line in enumerate(lines):
        if idx >= max_lines:
            remaining = len(lines) - max_lines
            annotated.append(f"[... truncated {remaining} remaining diff lines ...]")
            break

        hunk_match = _HUNK_HEADER_RE.match(line)
        if hunk_match:
            old_line = int(hunk_match.group(1))
            new_line = int(hunk_match.group(2))
            annotated.append(line)
            continue

        if line.startswith("+") and not line.startswith("+++"):
            annotated.append(f"[L{new_line}] {line}")
            valid_right_lines.add(new_line)
            new_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            annotated.append(f"[-L{old_line}] {line}")
            old_line += 1
        elif line.startswith("\\"):
            annotated.append(line)
        else:
            annotated.append(f"[L{new_line}] {line}")
            if new_line > 0:
                valid_right_lines.add(new_line)
            old_line += 1
            new_line += 1

    return "\n".join(annotated), valid_right_lines


def extract_reviewed_sha(body: str) -> str | None:
    """Extract the last reviewed commit SHA from a sticky PR comment body."""
    if not body:
        return None
    match = _SHA_MARKER_RE.search(body)
    return match.group(1) if match else None


def embed_markers(body: str, reviewed_sha: str = "") -> str:
    """Ensure the sticky comment marker and optional SHA marker are embedded."""
    parts: list[str] = []
    if SUMMARY_MARKER not in body:
        parts.append(SUMMARY_MARKER)
    if reviewed_sha and f"{SHA_MARKER_PREFIX}{reviewed_sha}" not in body:
        parts.append(f"{SHA_MARKER_PREFIX}{reviewed_sha} -->")
    clean_body = _SHA_MARKER_RE.sub("", body).strip()
    if parts:
        return f"{' '.join(parts)}\n{clean_body}"
    return clean_body
