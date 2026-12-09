"""Tests for configuration and model routing in pr_sentinel.config."""

from __future__ import annotations

import os
import sys
from types import ModuleType

import pytest

from pr_sentinel.config import build_adk_model, get_settings, normalize_gemini_env


def test_normalize_gemini_env_copies_to_google_api_key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    normalize_gemini_env()
    assert os.environ["GOOGLE_API_KEY"] == "test-gemini-key"


def test_normalize_gemini_env_does_not_overwrite_existing(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-val")
    monkeypatch.setenv("GOOGLE_API_KEY", "explicit-google-val")

    normalize_gemini_env()
    assert os.environ["GOOGLE_API_KEY"] == "explicit-google-val"


def test_get_settings_defaults(monkeypatch: pytest.MonkeyPatch):
    for key in (
        "LLM_MODEL",
        "LLM_API_BASE",
        "REVIEW_LANGUAGE",
        "REVIEW_EVENT",
        "MAX_INLINE_COMMENTS",
        "REVIEW_DRAFTS",
        "DRY_RUN",
    ):
        monkeypatch.delenv(key, raising=False)

    settings = get_settings()
    assert settings.llm_model == "gemini-flash-latest"
    assert settings.review_language == "fr"
    assert settings.review_event == "COMMENT"
    assert settings.max_inline_comments == 15
    assert settings.review_drafts is False
    assert settings.dry_run is False


def test_get_settings_invalid_review_event_falls_back_to_comment(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("REVIEW_EVENT", "APPROVE")
    assert get_settings().review_event == "COMMENT"

    monkeypatch.setenv("REVIEW_EVENT", "auto")
    assert get_settings().review_event == "AUTO"


def test_build_adk_model_native_gemini(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GEMINI_API_KEY", "my-gemini-key")
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("LLM_MODEL", "gemini-pro-latest")
    monkeypatch.delenv("LLM_API_BASE", raising=False)

    model = build_adk_model(get_settings())
    assert model == "gemini-pro-latest"
    assert os.environ["GOOGLE_API_KEY"] == "my-gemini-key"


def test_build_adk_model_uses_litellm_for_custom_provider(monkeypatch: pytest.MonkeyPatch):
    fake_mod = ModuleType("google.adk.models.lite_llm")

    class FakeLiteLlm:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    fake_mod.LiteLlm = FakeLiteLlm
    monkeypatch.setitem(sys.modules, "google.adk.models.lite_llm", fake_mod)
    monkeypatch.setenv("LLM_MODEL", "openai/gpt-4o")
    monkeypatch.setenv("LLM_API_BASE", "https://example.invalid/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-demo")

    model = build_adk_model(get_settings())
    assert isinstance(model, FakeLiteLlm)
    assert model.kwargs["model"] == "openai/gpt-4o"
    assert model.kwargs["api_base"] == "https://example.invalid/v1"
    assert model.kwargs["api_key"] == "sk-demo"
