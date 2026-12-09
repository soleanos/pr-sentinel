"""Local git inspection tools for 'pr-sentinel local' reviews."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from .diff_utils import annotate_patch_with_line_numbers, should_ignore_file


def _run_git(repo_root: Path, args: list[str]) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"git {' '.join(args)} failed")
    return proc.stdout


def collect_local_diff(
    repo_path: str = ".",
    base_ref: str | None = None,
    staged: bool = False,
    ignore_patterns: list[str] | None = None,
) -> dict[str, Any]:
    """Collect annotated local git changes for review.

    Args:
        repo_path: Path inside a git repository.
        base_ref: Optional base git ref (e.g., 'main', 'HEAD~1').
        staged: If True and base_ref is None, inspect staged changes only.
        ignore_patterns: Optional extra glob patterns to ignore.

    Returns:
        Dictionary with repo_root, branch, files list with annotated_patch, and skipped_files.
    """
    root = Path(_run_git(Path(repo_path), ["rev-parse", "--show-toplevel"]).strip()).resolve()
    branch = _run_git(root, ["rev-parse", "--abbrev-ref", "HEAD"]).strip()

    diff_args = ["diff", "--unified=3"]
    if base_ref:
        diff_args.append(f"{base_ref}...HEAD")
    elif staged:
        diff_args.append("--cached")

    raw_diff = _run_git(root, diff_args)
    if not raw_diff and not base_ref and not staged:
        raw_diff = _run_git(root, ["diff", "--unified=3", "HEAD"])

    files: list[dict[str, Any]] = []
    skipped: list[str] = []

    current_file: str | None = None
    current_lines: list[str] = []

    def _flush() -> None:
        if current_file is None:
            return
        if should_ignore_file(current_file, ignore_patterns):
            skipped.append(current_file)
            return
        patch = "\n".join(current_lines)
        annotated, valid_lines = annotate_patch_with_line_numbers(patch)
        additions = sum(
            1 for ln in current_lines if ln.startswith("+") and not ln.startswith("+++")
        )
        deletions = sum(
            1 for ln in current_lines if ln.startswith("-") and not ln.startswith("---")
        )
        files.append(
            {
                "filename": current_file,
                "status": "modified",
                "additions": additions,
                "deletions": deletions,
                "annotated_patch": annotated,
                "valid_comment_lines": sorted(valid_lines),
            }
        )

    for line in raw_diff.splitlines():
        if line.startswith("diff --git "):
            _flush()
            parts = line.split(" b/", 1)
            current_file = parts[1].strip() if len(parts) == 2 else None
            current_lines = []
        elif line.startswith(("index ", "--- ", "+++ ", "new file", "deleted file")):
            continue
        else:
            current_lines.append(line)
    _flush()

    return {
        "status": "ok",
        "repo_root": str(root),
        "branch": branch,
        "files_count": len(files),
        "skipped_files": skipped,
        "files": files,
    }


def make_read_local_file_tool(repo_root: str):
    """Build a path-sandboxed local file reader tool bound to repo_root."""
    resolved_root = Path(repo_root).resolve()

    def read_local_file(path: str, start_line: int = 1, end_line: int = 250) -> dict[str, Any]:
        """Read a slice of a file inside the local repository for context verification.

        Args:
            path: Relative path inside the repository.
            start_line: 1-based start line.
            end_line: 1-based end line (max 400 lines per call).

        Returns:
            Dictionary with line-numbered file content or an error.
        """
        target = (resolved_root / path).resolve()
        try:
            target.relative_to(resolved_root)
        except ValueError:
            return {"status": "error", "detail": "Access denied: path outside repository root."}

        if not target.is_file():
            return {"status": "not_found", "path": path}

        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        total = len(lines)
        start = max(1, start_line)
        end = min(total, max(start, min(end_line, start + 399)))
        numbered = "\n".join(f"{idx}: {lines[idx - 1]}" for idx in range(start, end + 1))
        return {
            "status": "ok",
            "path": path,
            "start_line": start,
            "end_line": end,
            "total_lines": total,
            "content": numbered,
        }

    return read_local_file
