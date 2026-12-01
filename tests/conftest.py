"""Shared pytest fixtures for wp-content-mcp tests."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _set_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default env so WordPressClient() constructs without arguments."""
    monkeypatch.setenv("WP_URL", "https://example.com/")
    monkeypatch.setenv("WP_USERNAME", "editor")
    monkeypatch.setenv("WP_APP_PASSWORD", "abcd efgh ijkl mnop")
    monkeypatch.delenv("WP_ALLOW_HTTP", raising=False)


@pytest.fixture
def api() -> str:
    return "https://example.com/wp-json/"
