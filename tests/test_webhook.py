"""Tests for the FastAPI GitHub webhook server."""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

import pr_sentinel.webhook as webhook_mod


def _sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def test_health():
    client = TestClient(webhook_mod.app)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_webhook_rejects_invalid_signature(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "topsecret")
    client = TestClient(webhook_mod.app)
    resp = client.post(
        "/webhook/github",
        content=b"{}",
        headers={"X-GitHub-Event": "ping", "X-Hub-Signature-256": "sha256=wrong"},
    )
    assert resp.status_code == 401


def test_webhook_ping_valid_signature(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "topsecret")
    body = b'{"zen": "keep it simple"}'
    client = TestClient(webhook_mod.app)
    resp = client.post(
        "/webhook/github",
        content=body,
        headers={
            "X-GitHub-Event": "ping",
            "X-Hub-Signature-256": _sign(body, "topsecret"),
        },
    )
    assert resp.status_code == 200
    assert resp.json() == {"status": "pong"}


def test_webhook_pull_request_triggers_and_skips_draft(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)
    monkeypatch.setenv("REVIEW_DRAFTS", "false")
    scheduled: list[tuple[str, int]] = []

    async def fake_task(repo: str, pr_number: int) -> None:
        scheduled.append((repo, pr_number))

    monkeypatch.setattr(webhook_mod, "_run_review_task", fake_task)
    client = TestClient(webhook_mod.app)

    draft_payload = {
        "action": "opened",
        "repository": {"full_name": "alice/demo"},
        "pull_request": {"number": 10, "draft": True},
    }
    resp_draft = client.post(
        "/webhook/github",
        content=json.dumps(draft_payload).encode(),
        headers={"X-GitHub-Event": "pull_request"},
    )
    assert resp_draft.status_code == 200
    assert resp_draft.json()["status"] == "ignored"
    assert scheduled == []

    ready_payload = {
        "action": "synchronize",
        "repository": {"full_name": "alice/demo"},
        "pull_request": {"number": 10, "draft": False},
    }
    resp_ready = client.post(
        "/webhook/github",
        content=json.dumps(ready_payload).encode(),
        headers={"X-GitHub-Event": "pull_request"},
    )
    assert resp_ready.status_code == 200
    assert resp_ready.json() == {"status": "accepted", "repo": "alice/demo", "pr_number": 10}
    assert scheduled == [("alice/demo", 10)]


def test_webhook_issue_comment_review_command(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)
    scheduled: list[tuple[str, int]] = []

    async def fake_task(repo: str, pr_number: int) -> None:
        scheduled.append((repo, pr_number))

    monkeypatch.setattr(webhook_mod, "_run_review_task", fake_task)
    client = TestClient(webhook_mod.app)

    regular_comment = {
        "action": "created",
        "repository": {"full_name": "alice/demo"},
        "issue": {"number": 12, "pull_request": {"url": "..."}},
        "sender": {"type": "User"},
        "comment": {"body": "Looks good to me!"},
    }
    resp_ignored = client.post(
        "/webhook/github",
        content=json.dumps(regular_comment).encode(),
        headers={"X-GitHub-Event": "issue_comment"},
    )
    assert resp_ignored.json()["status"] == "ignored"

    trigger_comment = {
        "action": "created",
        "repository": {"full_name": "alice/demo"},
        "issue": {"number": 12, "pull_request": {"url": "..."}},
        "sender": {"type": "User"},
        "comment": {"body": "Hey bot, please /review this PR"},
    }
    resp_ok = client.post(
        "/webhook/github",
        content=json.dumps(trigger_comment).encode(),
        headers={"X-GitHub-Event": "issue_comment"},
    )
    assert resp_ok.status_code == 200
    assert resp_ok.json()["status"] == "accepted"
    assert scheduled == [("alice/demo", 12)]
