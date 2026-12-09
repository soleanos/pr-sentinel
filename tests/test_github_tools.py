"""Tests for GitHub REST API tools using mocked httpx.AsyncClient."""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import httpx
import pytest

from pr_sentinel.tools.diff_utils import SUMMARY_MARKER
from pr_sentinel.tools.github_tools import (
    get_file_content,
    get_pr_files,
    get_pr_metadata,
    submit_pr_review,
    upsert_summary_comment,
)


class _FakeResponse:
    def __init__(self, status_code: int, json_data: Any = None, text: str = ""):
        self.status_code = status_code
        self._json = json_data
        self.text = text

    def json(self) -> Any:
        return self._json


def test_get_pr_metadata_and_files(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")

    async def fake_get(self, url: str, **kwargs):
        if url.endswith("/pulls/7"):
            return _FakeResponse(
                200,
                {
                    "number": 7,
                    "title": "Add export",
                    "body": "Details",
                    "state": "open",
                    "draft": False,
                    "user": {"login": "alice"},
                    "base": {"ref": "main", "sha": "base123"},
                    "head": {"ref": "feat", "sha": "head456"},
                    "labels": [{"name": "enhancement"}],
                    "additions": 10,
                    "deletions": 2,
                    "changed_files": 2,
                    "html_url": "https://github.com/o/r/pull/7",
                },
            )
        if url.endswith("/pulls/7/files"):
            return _FakeResponse(
                200,
                [
                    {
                        "filename": "src/app.py",
                        "status": "modified",
                        "additions": 2,
                        "deletions": 0,
                        "patch": "@@ -1,1 +1,3 @@\n x = 1\n+y = 2\n+z = 3",
                    },
                    {
                        "filename": "package-lock.json",
                        "status": "modified",
                        "additions": 500,
                        "deletions": 10,
                    },
                ],
            )
        raise AssertionError(f"Unexpected GET {url}")

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    meta = asyncio.run(get_pr_metadata("o/r", 7))
    assert meta["status"] == "ok"
    assert meta["head_sha"] == "head456"

    files = asyncio.run(get_pr_files("o/r", 7))
    assert files["status"] == "ok"
    assert files["reviewed_count"] == 1
    assert files["skipped_files"] == ["package-lock.json"]
    assert "[L2] +y = 2" in files["files"][0]["annotated_patch"]


def test_get_file_content_decodes_base64(monkeypatch: pytest.MonkeyPatch):
    encoded = base64.b64encode(b"line1\nline2\nline3").decode("ascii")

    async def fake_get(self, url: str, **kwargs):
        return _FakeResponse(200, {"content": encoded})

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    res = asyncio.run(get_file_content("o/r", "src/a.py", "main", start_line=2, end_line=3))
    assert res["status"] == "ok"
    assert "2: line2" in res["content"]
    assert "1: line1" not in res["content"]


def test_submit_pr_review_422_fallback_and_dry_run(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("DRY_RUN", "true")

    dry = asyncio.run(
        submit_pr_review(
            "o/r",
            7,
            "head456",
            "Overview",
            comments=[{"path": "a.py", "line": 10, "body": "Fix me"}],
            event="REQUEST_CHANGES",
        )
    )
    assert dry["status"] == "dry_run"
    assert dry["event"] == "COMMENT"  # guarded unless REVIEW_EVENT=AUTO

    monkeypatch.setenv("DRY_RUN", "false")
    calls: list[dict] = []

    async def fake_post(self, url: str, **kwargs):
        calls.append(kwargs["json"])
        if len(calls) == 1:
            return _FakeResponse(422, text="Line could not be resolved")
        return _FakeResponse(200, {"id": 999, "html_url": "https://github.com/o/r/pull/7#review-999"})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    res = asyncio.run(
        submit_pr_review(
            "o/r",
            7,
            "head456",
            "Overview",
            comments=[{"path": "a.py", "line": 10, "body": "Fix me"}],
        )
    )
    assert res["status"] == "ok_fallback"
    assert res["review_id"] == 999
    assert "a.py:10" in calls[1]["body"]


def test_upsert_summary_comment_updates_existing(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("DRY_RUN", "false")
    patched: list[dict] = []

    async def fake_get(self, url: str, **kwargs):
        return _FakeResponse(200, [{"id": 55, "body": f"{SUMMARY_MARKER}\nOld review"}])

    async def fake_patch(self, url: str, **kwargs):
        patched.append({"url": url, "json": kwargs["json"]})
        return _FakeResponse(200, {"id": 55, "html_url": "https://github.com/o/r/issues/7#issuecomment-55"})

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    monkeypatch.setattr(httpx.AsyncClient, "patch", fake_patch)

    res = asyncio.run(upsert_summary_comment("o/r", 7, "New summary", reviewed_sha="deadbeef"))
    assert res["status"] == "updated"
    assert res["comment_id"] == 55
    assert "<!-- pr-sentinel-sha:deadbeef -->" in patched[0]["json"]["body"]
