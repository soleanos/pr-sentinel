"""CLI entry point for PR Sentinel."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(name)s - %(message)s",
    )


def _apply_common_overrides(args: argparse.Namespace) -> None:
    if getattr(args, "model", None):
        os.environ["LLM_MODEL"] = args.model
    if getattr(args, "lang", None):
        os.environ["REVIEW_LANGUAGE"] = args.lang
    if getattr(args, "dry_run", False):
        os.environ["DRY_RUN"] = "true"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pr-sentinel",
        description="AI Pull Request code review agent built with Google ADK & Gemini API.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    review_p = sub.add_parser("review", help="Review a GitHub Pull Request")
    review_p.add_argument("repo", help="Repository in 'owner/repo' format")
    review_p.add_argument("pr_number", type=int, help="Pull Request number")
    review_p.add_argument("--dry-run", action="store_true", help="Do not post comments to GitHub")
    review_p.add_argument("--output", "-o", help="Write final report to a Markdown file")
    review_p.add_argument("--model", help="Override LLM_MODEL (e.g. gemini-pro-latest)")
    review_p.add_argument("--lang", help="Override REVIEW_LANGUAGE (e.g. fr, en)")

    local_p = sub.add_parser("local", help="Review local git changes")
    local_p.add_argument("--path", default=".", help="Path to local git repository")
    local_p.add_argument("--base", help="Base git ref (e.g. main, HEAD~1)")
    local_p.add_argument("--staged", action="store_true", help="Review staged changes only")
    local_p.add_argument("--output", "-o", help="Write final report to a Markdown file")
    local_p.add_argument("--model", help="Override LLM_MODEL")
    local_p.add_argument("--lang", help="Override REVIEW_LANGUAGE")

    webhook_p = sub.add_parser("webhook", help="Start the GitHub webhook FastAPI server")
    webhook_p.add_argument("--host", default="0.0.0.0", help="Bind address")
    webhook_p.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("PORT", "8000")),
        help="Listen port",
    )

    return parser


def main(argv: list[str] | None = None) -> None:
    _configure_logging()
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "webhook":
        import uvicorn

        from .webhook import app

        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
        return

    _apply_common_overrides(args)

    if args.command == "review":
        from .runner import run_pr_review

        output = asyncio.run(
            run_pr_review(
                repo=args.repo,
                pr_number=args.pr_number,
                output_file=args.output,
                dry_run=True if args.dry_run else None,
            )
        )
        if output:
            print(output)
        return

    if args.command == "local":
        from .runner import run_local_review

        output = asyncio.run(
            run_local_review(
                repo_path=args.path,
                base_ref=args.base,
                staged=args.staged,
                output_file=args.output,
            )
        )
        if output:
            print(output)
        return


if __name__ == "__main__":
    main(sys.argv[1:])
