"""Per-PR JSON state store for incremental reviews and sticky comments."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from .config import get_settings

_locks: dict[str, asyncio.Lock] = {}


def _state_key(repo: str, pr_number: int) -> str:
    return f"{repo}#{pr_number}"


def _state_file(key: str, state_dir: Path | None = None) -> Path:
    """Map a state key to a filesystem-safe JSON path."""
    base_dir = state_dir or get_settings().state_dir
    safe = key.replace("/", "__").replace("#", "_pr")
    return base_dir / f"{safe}.json"


def _get_lock(key: str) -> asyncio.Lock:
    if key not in _locks:
        _locks[key] = asyncio.Lock()
    return _locks[key]


async def get_pr_state(repo: str, pr_number: int) -> dict[str, Any]:
    """Read the persisted state dictionary for a PR, or {} if missing/corrupted."""
    key = _state_key(repo, pr_number)
    async with _get_lock(key):
        path = _state_file(key)
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError):
            return {}


async def update_pr_state(repo: str, pr_number: int, **fields: Any) -> dict[str, Any]:
    """Merge fields into the persisted state for a PR and return the updated dict."""
    key = _state_key(repo, pr_number)
    async with _get_lock(key):
        path = _state_file(key)
        current: dict[str, Any] = {}
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    current = loaded
            except (json.JSONDecodeError, OSError):
                current = {}
        current.update(fields)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(current, indent=2), encoding="utf-8")
        return current


async def get_last_reviewed_sha(repo: str, pr_number: int) -> str | None:
    """Return the last reviewed head commit SHA for a PR, or None."""
    state = await get_pr_state(repo, pr_number)
    sha = state.get("last_reviewed_sha")
    return str(sha) if sha else None


async def set_last_reviewed_sha(repo: str, pr_number: int, sha: str) -> None:
    """Persist the latest reviewed head commit SHA for a PR."""
    await update_pr_state(repo, pr_number, last_reviewed_sha=sha)
