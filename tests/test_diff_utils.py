"""Tests for diff parsing, line annotation, ignore rules, and sticky markers."""

from __future__ import annotations

from pr_sentinel.tools.diff_utils import (
    SUMMARY_MARKER,
    annotate_patch_with_line_numbers,
    embed_markers,
    extract_reviewed_sha,
    should_ignore_file,
)


def test_should_ignore_default_and_custom_patterns():
    assert should_ignore_file("uv.lock") is True
    assert should_ignore_file("frontend/package-lock.json") is True
    assert should_ignore_file("assets/logo.png") is True
    assert should_ignore_file("dist/bundle.js") is True
    assert should_ignore_file("src/app.py") is False
    assert should_ignore_file("docs/generated/api.md", extra_patterns=["docs/generated/**"]) is True


def test_annotate_patch_with_line_numbers():
    patch = (
        "@@ -10,4 +10,5 @@ def demo():\n"
        " line_ten = 1\n"
        "-old_line = 2\n"
        "+new_line_a = 20\n"
        "+new_line_b = 30\n"
        " trailing = 4"
    )
    annotated, valid_lines = annotate_patch_with_line_numbers(patch)
    assert "[L10]  line_ten = 1" in annotated
    assert "[-L11] -old_line = 2" in annotated
    assert "[L11] +new_line_a = 20" in annotated
    assert "[L12] +new_line_b = 30" in annotated
    assert "[L13]  trailing = 4" in annotated
    assert valid_lines == {10, 11, 12, 13}


def test_annotate_patch_truncates_long_diffs():
    lines = ["@@ -1,1 +1,20 @@"] + [f"+x_{i} = {i}" for i in range(20)]
    annotated, valid_lines = annotate_patch_with_line_numbers("\n".join(lines), max_lines=6)
    assert "truncated 15 remaining diff lines" in annotated
    assert valid_lines == {1, 2, 3, 4, 5}


def test_embed_and_extract_sticky_markers():
    body = "## Revue PR Sentinel\nTout est OK."
    marked = embed_markers(body, reviewed_sha="a1b2c3d4e5")
    assert SUMMARY_MARKER in marked
    assert extract_reviewed_sha(marked) == "a1b2c3d4e5"

    updated = embed_markers(marked, reviewed_sha="ff00112233")
    assert updated.count(SUMMARY_MARKER) == 1
    assert extract_reviewed_sha(updated) == "ff00112233"
