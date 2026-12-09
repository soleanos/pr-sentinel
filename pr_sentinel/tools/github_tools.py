"""GitHub REST API tools for PR Sentinel."""

from __future__ import annotations

import base64
import logging
from typing import Any

import httpx
import yaml

from ..config import get_settings
from .diff_utils import (
    SUMMARY_MARKER,
    annotate_patch_with_line_numbers,
    embed_markers,
    extract_reviewed_sha,
    should_ignore_file,
)

logger = logging.getLogger(__name__)


def _github_headers(token: str | None = None) -> dict[str, str]:
    effective_token = token if token is not None else get_settings().github_token
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if effective_token:
        headers["Authorization"] = f"Bearer {effective_token}"
    return headers


def _api_base() -> str:
    return get_settings().github_api_url


async def get_pr_metadata(repo: str, pr_number: int) -> dict[str, Any]:
    """Fetch metadata for a GitHub Pull Request.

    Args:
        repo: Full repository name in 'owner/repo' format.
        pr_number: Pull Request number.

    Returns:
        Dictionary containing title, body, author, state, draft status,
        base/head branches and commit SHAs, labels, and diff stats.
    """
    url = f"{_api_base()}/repos/{repo}/pulls/{pr_number}"
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(url, headers=_github_headers())
        if resp.status_code >= 400:
            return {"status": "error", "http_status": resp.status_code, "detail": resp.text}
        data = resp.json()

    return {
        "status": "ok",
        "repo": repo,
        "number": data.get("number"),
        "title": data.get("title", ""),
        "body": data.get("body") or "",
        "state": data.get("state", ""),
        "draft": bool(data.get("draft", False)),
        "author": (data.get("user") or {}).get("login", ""),
        "base_branch": (data.get("base") or {}).get("ref", ""),
        "base_sha": (data.get("base") or {}).get("sha", ""),
        "head_branch": (data.get("head") or {}).get("ref", ""),
        "head_sha": (data.get("head") or {}).get("sha", ""),
        "labels": [lbl.get("name", "") for lbl in data.get("labels", [])],
        "additions": data.get("additions", 0),
        "deletions": data.get("deletions", 0),
        "changed_files": data.get("changed_files", 0),
        "html_url": data.get("html_url", ""),
    }


async def get_pr_files(
    repo: str, pr_number: int, ignore_patterns: list[str] | None = None
) -> dict[str, Any]:
    """Fetch changed files and line-numbered diffs for a Pull Request.

    Ignored files (lockfiles, minified bundles, binary assets, or custom patterns)
    are excluded from diffs and reported in 'skipped_files'.

    Args:
        repo: Full repository name in 'owner/repo' format.
        pr_number: Pull Request number.
        ignore_patterns: Optional extra glob patterns to exclude.

    Returns:
        Dictionary with 'files' (each containing filename, status, additions,
        deletions, annotated_patch, valid_comment_lines) and 'skipped_files'.
    """
    raw_files: list[dict[str, Any]] = []
    page = 1
    async with httpx.AsyncClient(timeout=30) as client:
        while True:
            url = f"{_api_base()}/repos/{repo}/pulls/{pr_number}/files"
            resp = await client.get(
                url,
                headers=_github_headers(),
                params={"per_page": 100, "page": page},
            )
            if resp.status_code >= 400:
                return {"status": "error", "http_status": resp.status_code, "detail": resp.text}
            batch = resp.json()
            if not batch:
                break
            raw_files.extend(batch)
            if len(batch) < 100:
                break
            page += 1

    reviewed_files: list[dict[str, Any]] = []
    skipped_files: list[str] = []

    for item in raw_files:
        filename = item.get("filename", "")
        if should_ignore_file(filename, ignore_patterns):
            skipped_files.append(filename)
            continue

        patch = item.get("patch", "")
        annotated_patch, valid_lines = annotate_patch_with_line_numbers(patch)
        reviewed_files.append(
            {
                "filename": filename,
                "status": item.get("status", "modified"),
                "additions": item.get("additions", 0),
                "deletions": item.get("deletions", 0),
                "annotated_patch": annotated_patch,
                "valid_comment_lines": sorted(valid_lines),
                "has_patch": bool(patch),
            }
        )

    return {
        "status": "ok",
        "total_changed": len(raw_files),
        "reviewed_count": len(reviewed_files),
        "skipped_files": skipped_files,
        "files": reviewed_files,
    }


async def get_commit_comparison(
    repo: str, base_sha: str, head_sha: str, ignore_patterns: list[str] | None = None
) -> dict[str, Any]:
    """Compare two commits in a repository for incremental PR reviews.

    Args:
        repo: Full repository name in 'owner/repo' format.
        base_sha: Base commit SHA (usually the last reviewed commit).
        head_sha: Head commit SHA to review up to.
        ignore_patterns: Optional extra glob patterns to exclude.

    Returns:
        Dictionary with commit messages and annotated file diffs between base and head.
    """
    url = f"{_api_base()}/repos/{repo}/compare/{base_sha}...{head_sha}"
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(url, headers=_github_headers())
        if resp.status_code >= 400:
            return {"status": "error", "http_status": resp.status_code, "detail": resp.text}
        data = resp.json()

    files_out: list[dict[str, Any]] = []
    skipped: list[str] = []
    for item in data.get("files", []):
        filename = item.get("filename", "")
        if should_ignore_file(filename, ignore_patterns):
            skipped.append(filename)
            continue
        patch = item.get("patch", "")
        annotated_patch, valid_lines = annotate_patch_with_line_numbers(patch)
        files_out.append(
            {
                "filename": filename,
                "status": item.get("status", "modified"),
                "additions": item.get("additions", 0),
                "deletions": item.get("deletions", 0),
                "annotated_patch": annotated_patch,
                "valid_comment_lines": sorted(valid_lines),
            }
        )

    commits = [
        {
            "sha": c.get("sha", "")[:8],
            "message": ((c.get("commit") or {}).get("message") or "").splitlines()[0],
        }
        for c in data.get("commits", [])
    ]

    return {
        "status": "ok",
        "ahead_by": data.get("ahead_by", 0),
        "commits": commits,
        "skipped_files": skipped,
        "files": files_out,
    }


async def get_file_content(
    repo: str, path: str, ref: str, start_line: int = 1, end_line: int = 250
) -> dict[str, Any]:
    """Fetch a slice of a repository file at a specific git ref or commit SHA.

    Use this to inspect surrounding code context before reporting subtle logic bugs.

    Args:
        repo: Full repository name in 'owner/repo' format.
        path: File path inside the repository.
        ref: Branch name, tag, or commit SHA.
        start_line: 1-based start line to return.
        end_line: 1-based inclusive end line to return (capped at 400 lines per call).

    Returns:
        Dictionary with line-numbered file content and total_lines, or not_found/error status.
    """
    clean_path = path.lstrip("/")
    url = f"{_api_base()}/repos/{repo}/contents/{clean_path}"
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(url, headers=_github_headers(), params={"ref": ref})
        if resp.status_code == 404:
            return {"status": "not_found", "path": clean_path, "ref": ref}
        if resp.status_code >= 400:
            return {"status": "error", "http_status": resp.status_code, "detail": resp.text}
        data = resp.json()

    if isinstance(data, list):
        return {"status": "error", "detail": f"'{clean_path}' is a directory, not a file."}

    encoded = data.get("content", "")
    if not encoded:
        return {"status": "error", "detail": "File content is empty or too large for Contents API."}

    try:
        decoded = base64.b64decode(encoded).decode("utf-8", errors="replace")
    except Exception as exc:
        return {"status": "error", "detail": f"Failed to decode file content: {exc}"}

    lines = decoded.splitlines()
    total = len(lines)
    start = max(1, start_line)
    end = min(total, max(start, min(end_line, start + 399)))
    numbered = "\n".join(f"{idx}: {lines[idx - 1]}" for idx in range(start, end + 1))

    return {
        "status": "ok",
        "path": clean_path,
        "ref": ref,
        "start_line": start,
        "end_line": end,
        "total_lines": total,
        "content": numbered,
        "raw_content": decoded if total <= 400 else "",
    }


async def list_pr_comments(repo: str, pr_number: int) -> dict[str, Any]:
    """List existing inline review comments and issue comments on a Pull Request.

    Use this to avoid posting duplicate inline comments on lines already reviewed,
    and to find an existing PR Sentinel summary comment.

    Args:
        repo: Full repository name in 'owner/repo' format.
        pr_number: Pull Request number.

    Returns:
        Dictionary containing existing inline_comments, sticky_comment_id, and last_reviewed_sha.
    """
    headers = _github_headers()
    base = _api_base()
    async with httpx.AsyncClient(timeout=30) as client:
        rev_resp = await client.get(
            f"{base}/repos/{repo}/pulls/{pr_number}/comments",
            headers=headers,
            params={"per_page": 100},
        )
        issue_resp = await client.get(
            f"{base}/repos/{repo}/issues/{pr_number}/comments",
            headers=headers,
            params={"per_page": 100},
        )

    if rev_resp.status_code >= 400:
        return {"status": "error", "http_status": rev_resp.status_code, "detail": rev_resp.text}
    if issue_resp.status_code >= 400:
        return {"status": "error", "http_status": issue_resp.status_code, "detail": issue_resp.text}

    inline_comments = [
        {
            "id": c.get("id"),
            "path": c.get("path"),
            "line": c.get("line") or c.get("original_line"),
            "author": (c.get("user") or {}).get("login", ""),
            "body": (c.get("body") or "")[:300],
        }
        for c in rev_resp.json()
    ]

    sticky_id: int | None = None
    last_sha: str | None = None
    for ic in issue_resp.json():
        body = ic.get("body") or ""
        if SUMMARY_MARKER in body:
            sticky_id = ic.get("id")
            last_sha = extract_reviewed_sha(body)

    return {
        "status": "ok",
        "inline_comments": inline_comments,
        "sticky_comment_id": sticky_id,
        "last_reviewed_sha": last_sha,
    }


def _normalize_inline_comments(
    comments: list[dict[str, Any]], max_comments: int
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in comments:
        if len(normalized) >= max_comments:
            break
        path = str(item.get("path", "")).strip()
        body = str(item.get("body", "")).strip()
        try:
            line = int(item.get("line", 0))
        except (TypeError, ValueError):
            line = 0
        if not path or not body or line <= 0:
            continue
        side = str(item.get("side", "RIGHT")).upper()
        if side not in {"LEFT", "RIGHT"}:
            side = "RIGHT"
        normalized.append({"path": path, "line": line, "side": side, "body": body})
    return normalized


async def submit_pr_review(
    repo: str,
    pr_number: int,
    commit_sha: str,
    summary_body: str,
    comments: list[dict[str, Any]] | None = None,
    event: str = "COMMENT",
) -> dict[str, Any]:
    """Submit a formal GitHub Pull Request review with optional inline comments.

    Each comment dictionary must include:
      - path: relative file path
      - line: integer new-file line number from [L<n>] in annotated_patch
      - body: Markdown explanation (may include a ```suggestion block)
      - side: optional, defaults to 'RIGHT'

    Args:
        repo: Full repository name in 'owner/repo' format.
        pr_number: Pull Request number.
        commit_sha: Head commit SHA of the PR.
        summary_body: Short overview message for the review submission.
        comments: List of inline comment dicts.
        event: 'COMMENT', 'REQUEST_CHANGES', or 'APPROVE'
            (restricted to COMMENT unless REVIEW_EVENT=AUTO).

    Returns:
        Result dictionary with status, review_id, inline_count, and fallback status if 422 occurred.
    """
    settings = get_settings()
    allowed_event = event.upper() if settings.review_event == "AUTO" else "COMMENT"
    if allowed_event not in {"COMMENT", "REQUEST_CHANGES", "APPROVE"}:
        allowed_event = "COMMENT"

    normalized = _normalize_inline_comments(comments or [], settings.max_inline_comments)

    if settings.dry_run:
        return {
            "status": "dry_run",
            "event": allowed_event,
            "commit_sha": commit_sha,
            "inline_count": len(normalized),
            "comments": normalized,
            "summary_body": summary_body,
        }

    url = f"{_api_base()}/repos/{repo}/pulls/{pr_number}/reviews"
    payload: dict[str, Any] = {
        "commit_id": commit_sha,
        "body": summary_body,
        "event": allowed_event,
        "comments": normalized,
    }

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(url, headers=_github_headers(), json=payload)
        if resp.status_code < 400:
            data = resp.json()
            return {
                "status": "ok",
                "review_id": data.get("id"),
                "html_url": data.get("html_url", ""),
                "inline_count": len(normalized),
                "event": allowed_event,
            }

        # Fallback if GitHub rejects one or more inline comment line positions (HTTP 422)
        if resp.status_code == 422 and normalized:
            logger.warning(
                "GitHub returned 422 for %d inline comments on %s#%d — falling back to summary",
                len(normalized),
                repo,
                pr_number,
            )
            header = "\n\n### Remarques inline (repli suite à un décalage de ligne)\n"
            extra_notes = header + "\n".join(
                f"- **{c['path']}:{c['line']}** — {c['body']}" for c in normalized
            )
            fallback_payload = {
                "commit_id": commit_sha,
                "body": f"{summary_body}{extra_notes}",
                "event": allowed_event,
            }
            fb_resp = await client.post(url, headers=_github_headers(), json=fallback_payload)
            if fb_resp.status_code < 400:
                fb_data = fb_resp.json()
                return {
                    "status": "ok_fallback",
                    "review_id": fb_data.get("id"),
                    "inline_count": 0,
                    "fallback_notes_count": len(normalized),
                }
            return {
                "status": "error",
                "http_status": fb_resp.status_code,
                "detail": fb_resp.text,
            }

        return {"status": "error", "http_status": resp.status_code, "detail": resp.text}


async def upsert_summary_comment(
    repo: str, pr_number: int, body: str, reviewed_sha: str = ""
) -> dict[str, Any]:
    """Create or update the sticky PR Sentinel summary comment on a Pull Request.

    Args:
        repo: Full repository name in 'owner/repo' format.
        pr_number: Pull Request number.
        body: Full Markdown summary report (risk badge, findings overview, score table).
        reviewed_sha: Head commit SHA reviewed, stored invisibly for incremental reviews.

    Returns:
        Dictionary with status ('created', 'updated', 'dry_run', or 'error') and comment_id.
    """
    settings = get_settings()
    marked_body = embed_markers(body, reviewed_sha=reviewed_sha)

    if settings.dry_run:
        return {
            "status": "dry_run",
            "reviewed_sha": reviewed_sha,
            "body_preview": marked_body[:500],
        }

    base = _api_base()
    headers = _github_headers()
    async with httpx.AsyncClient(timeout=30) as client:
        list_resp = await client.get(
            f"{base}/repos/{repo}/issues/{pr_number}/comments",
            headers=headers,
            params={"per_page": 100},
        )
        if list_resp.status_code >= 400:
            return {
                "status": "error",
                "http_status": list_resp.status_code,
                "detail": list_resp.text,
            }

        existing_id: int | None = None
        for comment in list_resp.json():
            if SUMMARY_MARKER in (comment.get("body") or ""):
                existing_id = comment.get("id")

        if existing_id is not None:
            patch_resp = await client.patch(
                f"{base}/repos/{repo}/issues/comments/{existing_id}",
                headers=headers,
                json={"body": marked_body},
            )
            if patch_resp.status_code >= 400:
                return {
                    "status": "error",
                    "http_status": patch_resp.status_code,
                    "detail": patch_resp.text,
                }
            return {
                "status": "updated",
                "comment_id": existing_id,
                "html_url": patch_resp.json().get("html_url", ""),
            }

        post_resp = await client.post(
            f"{base}/repos/{repo}/issues/{pr_number}/comments",
            headers=headers,
            json={"body": marked_body},
        )
        if post_resp.status_code >= 400:
            return {
                "status": "error",
                "http_status": post_resp.status_code,
                "detail": post_resp.text,
            }
        data = post_resp.json()
        return {
            "status": "created",
            "comment_id": data.get("id"),
            "html_url": data.get("html_url", ""),
        }


async def fetch_repo_review_config(repo: str, ref: str) -> dict[str, Any]:
    """Load optional .pr-sentinel.yml configuration from the target repository."""
    if not get_settings().github_token:
        return {}
    try:
        res = await get_file_content(repo, ".pr-sentinel.yml", ref, start_line=1, end_line=200)
        if res.get("status") != "ok":
            return {}
        raw_yaml = res.get("raw_content") or ""
        if not raw_yaml:
            return {}
        parsed = yaml.safe_load(raw_yaml)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        logger.debug("Could not load .pr-sentinel.yml from %s@%s", repo, ref, exc_info=True)
        return {}
