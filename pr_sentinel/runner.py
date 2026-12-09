"""Execution runner for GitHub Pull Request and local git diff reviews."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from .agent import create_agent
from .config import get_settings
from .state import get_last_reviewed_sha, set_last_reviewed_sha
from .tools.github_tools import (
    fetch_repo_review_config,
    get_pr_metadata,
    list_pr_comments,
    upsert_summary_comment,
)
from .tools.local_tools import collect_local_diff

logger = logging.getLogger(__name__)

_TRANSIENT_MARKERS = ("429", "503", "rate limit", "resource_exhausted", "unavailable", "timeout")


def _is_transient_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    name = type(exc).__name__.lower()
    return any(marker in msg or marker in name for marker in _TRANSIENT_MARKERS)


async def _run_agent_once(agent: Any, prompt: str) -> str:
    session_service = InMemorySessionService()
    session = await session_service.create_session(
        state={}, app_name="pr_sentinel", user_id="sentinel"
    )
    runner = Runner(
        app_name="pr_sentinel",
        agent=agent,
        session_service=session_service,
    )
    content = types.Content(role="user", parts=[types.Part(text=prompt)])

    final_text = ""
    async for event in runner.run_async(
        session_id=session.id, user_id=session.user_id, new_message=content
    ):
        if event.content and event.content.parts:
            chunk = "".join(part.text or "" for part in event.content.parts)
            if chunk and event.author == "pr_sentinel":
                final_text += chunk
    return final_text.strip()


async def _run_with_retries(agent_factory, prompt: str, max_attempts: int = 3) -> str:
    delay = 2.0
    for attempt in range(1, max_attempts + 1):
        try:
            agent = agent_factory()
            return await _run_agent_once(agent, prompt)
        except Exception as exc:
            if attempt >= max_attempts or not _is_transient_error(exc):
                raise
            logger.warning(
                "Transient LLM error on attempt %d/%d (%s) — retrying in %.1fs",
                attempt,
                max_attempts,
                exc,
                delay,
            )
            await asyncio.sleep(delay)
            delay *= 2
    raise RuntimeError("Unreachable retry state")


async def run_pr_review(
    repo: str,
    pr_number: int,
    output_file: str | None = None,
    dry_run: bool | None = None,
) -> str:
    """Execute a complete automated review on a GitHub Pull Request."""
    settings = get_settings()
    effective_dry_run = settings.dry_run if dry_run is None else dry_run

    meta = await get_pr_metadata(repo, pr_number)
    if meta.get("status") != "ok":
        raise RuntimeError(
            f"Unable to fetch PR metadata for {repo}#{pr_number}: {meta}"
        )

    head_sha = meta.get("head_sha", "")
    if meta.get("draft") and not settings.review_drafts:
        msg = f"PR {repo}#{pr_number} is a draft and REVIEW_DRAFTS=false; skipping."
        logger.info(msg)
        return msg

    comments_info = await list_pr_comments(repo, pr_number)
    sticky_sha = (
        comments_info.get("last_reviewed_sha")
        if comments_info.get("status") == "ok"
        else None
    )
    local_sha = await get_last_reviewed_sha(repo, pr_number)
    last_reviewed_sha = sticky_sha or local_sha

    if last_reviewed_sha and head_sha and last_reviewed_sha == head_sha:
        msg = f"No new commits since last review ({head_sha[:8]})."
        logger.info(msg)
        return msg

    repo_config = await fetch_repo_review_config(repo, head_sha or "HEAD")

    if not effective_dry_run:
        await upsert_summary_comment(
            repo,
            pr_number,
            (
                f"🔄 **PR Sentinel — Revue en cours…**\n\n"
                f"Analyse de la PR `#{pr_number}` (`{head_sha[:8]}`) avec `{settings.llm_model}`."
            ),
            reviewed_sha=last_reviewed_sha or "",
        )

    incremental_hint = (
        f"Revue incrémentale : dernier commit déjà analysé = `{last_reviewed_sha}`, "
        f"nouveau `head_sha` = `{head_sha}`."
        if last_reviewed_sha
        else f"Première revue de la PR (head_sha = `{head_sha}`)."
    )
    ignore_hint = ""
    if extra_ignore := repo_config.get("ignore_patterns"):
        ignore_hint = f" Patterns d'exclusion supplémentaires (.pr-sentinel.yml) : {extra_ignore}."

    prompt = (
        f"Effectue la revue complète de la Pull Request #{pr_number} sur `{repo}`.\n"
        f"{incremental_hint}{ignore_hint}\n"
        f"Titre : {meta.get('title')}\n"
        "Suis le workflow complet et publie les commentaires inline puis "
        "le commentaire récapitulatif sticky."
    )

    logger.info("Starting PR review | repo=%s pr=#%d sha=%s", repo, pr_number, head_sha[:8])
    try:
        final_text = await _run_with_retries(
            lambda: create_agent(mode="github", repo_config=repo_config),
            prompt,
        )
    except Exception:
        if not effective_dry_run:
            await upsert_summary_comment(
                repo,
                pr_number,
                (
                    f"❌ **PR Sentinel — Échec de l'analyse**\n\n"
                    f"L'analyse de la PR `#{pr_number}` a rencontré une erreur. "
                    f"Commentez `/review` pour relancer."
                ),
                reviewed_sha=last_reviewed_sha or "",
            )
        raise

    if head_sha and not effective_dry_run:
        await set_last_reviewed_sha(repo, pr_number, head_sha)

    if output_file and final_text:
        Path(output_file).write_text(final_text, encoding="utf-8")
        logger.info("Saved review output to %s", output_file)

    return final_text


async def run_local_review(
    repo_path: str = ".",
    base_ref: str | None = None,
    staged: bool = False,
    output_file: str | None = None,
) -> str:
    """Execute a code review against local uncommitted or branch git changes."""
    diff_bundle = collect_local_diff(repo_path=repo_path, base_ref=base_ref, staged=staged)
    files = diff_bundle.get("files", [])
    if not files:
        return "Aucune modification locale détectée à analyser."

    payload = json.dumps(diff_bundle, ensure_ascii=False, indent=2)
    prompt = (
        f"Effectue une revue de code locale sur la branche `{diff_bundle.get('branch')}`.\n"
        f"Voici les fichiers modifiés et leurs patches numérotés :\n\n```json\n{payload}\n```"
    )
    final_text = await _run_with_retries(
        lambda: create_agent(mode="local", repo_root=diff_bundle.get("repo_root", repo_path)),
        prompt,
    )
    if output_file and final_text:
        Path(output_file).write_text(final_text, encoding="utf-8")
    return final_text
