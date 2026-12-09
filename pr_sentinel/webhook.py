"""FastAPI GitHub webhook server for PR Sentinel."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request

from .config import get_settings

logger = logging.getLogger(__name__)
app = FastAPI(title="PR Sentinel Webhook", version="0.1.0")

_REVIEW_CMD_RE = re.compile(r"(?i)(?:^|\s)/review(?:\s|$)")


def _verify_github_signature(body: bytes, signature_header: str | None, secret: str) -> bool:
    if not secret:
        return True
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness probe endpoint."""
    return {"status": "ok"}


@app.post("/webhook/github")
async def github_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_github_event: str = Header(default=""),
    x_hub_signature_256: str | None = Header(default=None),
) -> dict:
    """Receive GitHub webhook events and trigger PR Sentinel reviews."""
    settings = get_settings()
    raw_body = await request.body()

    if not _verify_github_signature(raw_body, x_hub_signature_256, settings.github_webhook_secret):
        raise HTTPException(status_code=401, detail="Invalid GitHub webhook signature")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    if x_github_event == "ping":
        return {"status": "pong"}

    repo_name = (payload.get("repository") or {}).get("full_name", "")
    action = payload.get("action", "")

    if x_github_event == "pull_request":
        if action not in {"opened", "synchronize", "reopened"}:
            return {"status": "ignored", "reason": f"unsupported pull_request action: {action}"}
        pr = payload.get("pull_request") or {}
        if pr.get("draft") and not settings.review_drafts:
            return {"status": "ignored", "reason": "draft PR"}
        pr_number = pr.get("number")
        if not repo_name or not pr_number:
            raise HTTPException(status_code=400, detail="Missing repository or pull_request.number")
        background_tasks.add_task(_run_review_task, repo_name, int(pr_number))
        return {"status": "accepted", "repo": repo_name, "pr_number": int(pr_number)}

    if x_github_event == "issue_comment":
        if action != "created":
            return {"status": "ignored", "reason": f"unsupported issue_comment action: {action}"}
        issue = payload.get("issue") or {}
        if "pull_request" not in issue:
            return {"status": "ignored", "reason": "comment is not on a Pull Request"}
        sender_type = ((payload.get("sender") or {}).get("type") or "").lower()
        if sender_type == "bot":
            return {"status": "ignored", "reason": "bot comment ignored"}
        comment_body = (payload.get("comment") or {}).get("body") or ""
        if not _REVIEW_CMD_RE.search(comment_body):
            return {"status": "ignored", "reason": "no /review trigger found"}
        pr_number = issue.get("number")
        if not repo_name or not pr_number:
            raise HTTPException(status_code=400, detail="Missing repository or issue.number")
        background_tasks.add_task(_run_review_task, repo_name, int(pr_number))
        return {"status": "accepted", "repo": repo_name, "pr_number": int(pr_number)}

    return {"status": "ignored", "reason": f"unsupported event: {x_github_event}"}


async def _run_review_task(repo: str, pr_number: int) -> None:
    logger.info("Webhook review started | repo=%s pr=#%d", repo, pr_number)
    try:
        from .runner import run_pr_review

        await run_pr_review(repo, pr_number)
        logger.info("Webhook review completed | repo=%s pr=#%d", repo, pr_number)
    except Exception:
        logger.exception("Webhook review failed | repo=%s pr=#%d", repo, pr_number)
