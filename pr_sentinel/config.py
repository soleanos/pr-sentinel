"""Configuration management for PR Sentinel."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv()


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int) -> int:
    if not value:
        return default
    try:
        return int(value.strip())
    except ValueError:
        return default


def _parse_float(value: str | None, default: float) -> float:
    if not value:
        return default
    try:
        return float(value.strip())
    except ValueError:
        return default


def _parse_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def normalize_gemini_env() -> None:
    """Propagate GEMINI_API_KEY to GOOGLE_API_KEY when the latter is unset."""
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    google_key = os.getenv("GOOGLE_API_KEY", "").strip()
    if gemini_key and not google_key:
        os.environ["GOOGLE_API_KEY"] = gemini_key


@dataclass
class Settings:
    """Runtime configuration loaded dynamically from environment variables."""

    llm_model: str = "gemini-flash-latest"
    llm_api_base: str | None = None
    llm_api_key: str | None = None
    llm_max_output_tokens: int = 8192
    llm_temperature: float = 0.2
    review_language: str = "fr"
    review_event: str = "COMMENT"
    max_inline_comments: int = 15
    review_drafts: bool = False
    dry_run: bool = False
    github_token: str = ""
    github_api_url: str = "https://api.github.com"
    github_webhook_secret: str = ""
    mcp_server_url: str = ""
    mcp_headers_json: str = ""
    mcp_tool_filter: list[str] = field(default_factory=list)
    state_dir: Path = field(
        default_factory=lambda: Path(tempfile.gettempdir()) / "pr_sentinel_states"
    )


def get_settings() -> Settings:
    """Build a Settings object from current environment variables."""
    review_event = os.getenv("REVIEW_EVENT", "COMMENT").strip().upper()
    if review_event not in {"COMMENT", "AUTO"}:
        review_event = "COMMENT"

    state_dir_env = os.getenv("REVIEW_STATE_DIR", "").strip()
    state_dir = (
        Path(state_dir_env)
        if state_dir_env
        else Path(tempfile.gettempdir()) / "pr_sentinel_states"
    )

    api_base = os.getenv("LLM_API_BASE", "").strip() or None
    api_key = os.getenv("LLM_API_KEY", "").strip() or None

    return Settings(
        llm_model=os.getenv("LLM_MODEL", "gemini-flash-latest").strip() or "gemini-flash-latest",
        llm_api_base=api_base,
        llm_api_key=api_key,
        llm_max_output_tokens=_parse_int(os.getenv("LLM_MAX_OUTPUT_TOKENS"), 8192),
        llm_temperature=_parse_float(os.getenv("LLM_TEMPERATURE"), 0.2),
        review_language=os.getenv("REVIEW_LANGUAGE", "fr").strip() or "fr",
        review_event=review_event,
        max_inline_comments=max(1, _parse_int(os.getenv("MAX_INLINE_COMMENTS"), 15)),
        review_drafts=_parse_bool(os.getenv("REVIEW_DRAFTS"), False),
        dry_run=_parse_bool(os.getenv("DRY_RUN"), False),
        github_token=os.getenv("GITHUB_TOKEN", "").strip(),
        github_api_url=os.getenv("GITHUB_API_URL", "https://api.github.com").rstrip("/"),
        github_webhook_secret=os.getenv("GITHUB_WEBHOOK_SECRET", "").strip(),
        mcp_server_url=os.getenv("MCP_SERVER_URL", "").strip(),
        mcp_headers_json=os.getenv("MCP_HEADERS_JSON", "").strip(),
        mcp_tool_filter=_parse_csv(os.getenv("MCP_TOOL_FILTER")),
        state_dir=state_dir,
    )


def build_adk_model(settings: Settings) -> Any:
    """Return a native Gemini model name or a LiteLlm wrapper when needed."""
    is_native_gemini = settings.llm_model.startswith("gemini-") and not settings.llm_api_base
    if is_native_gemini:
        normalize_gemini_env()
        return settings.llm_model

    try:
        from google.adk.models.lite_llm import LiteLlm
    except ImportError as exc:
        raise RuntimeError(
            "LiteLLM is required for non-Gemini models or custom LLM_API_BASE. "
            "Install it with: pip install 'pr-sentinel[litellm]'"
        ) from exc

    kwargs: dict[str, Any] = {"model": settings.llm_model}
    if settings.llm_api_base:
        kwargs["api_base"] = settings.llm_api_base
    if settings.llm_api_key:
        kwargs["api_key"] = settings.llm_api_key
    return LiteLlm(**kwargs)
