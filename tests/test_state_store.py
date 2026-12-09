"""Tests for the per-PR state store in pr_sentinel.state."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import pr_sentinel.state as state_mod


@pytest.fixture(autouse=True)
def isolate_state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REVIEW_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(state_mod, "_locks", {})


def test_get_returns_none_when_no_state():
    result = asyncio.run(state_mod.get_last_reviewed_sha("owner/repo", 1))
    assert result is None


def test_set_then_get_returns_sha():
    asyncio.run(state_mod.set_last_reviewed_sha("owner/repo", 1, "abc12345"))
    result = asyncio.run(state_mod.get_last_reviewed_sha("owner/repo", 1))
    assert result == "abc12345"


def test_set_overwrites_previous_sha():
    asyncio.run(state_mod.set_last_reviewed_sha("owner/repo", 1, "sha1"))
    asyncio.run(state_mod.set_last_reviewed_sha("owner/repo", 1, "sha2"))
    result = asyncio.run(state_mod.get_last_reviewed_sha("owner/repo", 1))
    assert result == "sha2"


def test_different_prs_use_different_files(tmp_path: Path):
    asyncio.run(state_mod.set_last_reviewed_sha("owner/repo", 1, "sha_one"))
    asyncio.run(state_mod.set_last_reviewed_sha("owner/repo", 2, "sha_two"))

    files = list(tmp_path.iterdir())
    assert len(files) == 2
    assert asyncio.run(state_mod.get_last_reviewed_sha("owner/repo", 1)) == "sha_one"
    assert asyncio.run(state_mod.get_last_reviewed_sha("owner/repo", 2)) == "sha_two"


def test_state_file_name_is_filesystem_safe(tmp_path: Path):
    asyncio.run(state_mod.set_last_reviewed_sha("org/my-repo", 42, "deadbeef"))
    files = list(tmp_path.iterdir())
    assert len(files) == 1
    name = files[0].name
    assert "/" not in name
    assert "#" not in name
    data = json.loads(files[0].read_text(encoding="utf-8"))
    assert data == {"last_reviewed_sha": "deadbeef"}


def test_concurrent_writes_same_pr_do_not_corrupt():
    async def run():
        tasks = [
            state_mod.set_last_reviewed_sha("owner/repo", 1, f"sha_{i}")
            for i in range(10)
        ]
        await asyncio.gather(*tasks)
        return await state_mod.get_last_reviewed_sha("owner/repo", 1)

    final = asyncio.run(run())
    assert final is not None
    assert final.startswith("sha_")


def test_get_returns_empty_on_corrupted_file():
    key = state_mod._state_key("owner/repo", 9)
    path = state_mod._state_file(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not valid json", encoding="utf-8")

    assert asyncio.run(state_mod.get_pr_state("owner/repo", 9)) == {}
    assert asyncio.run(state_mod.get_last_reviewed_sha("owner/repo", 9)) is None
