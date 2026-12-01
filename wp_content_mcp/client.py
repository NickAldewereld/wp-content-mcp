"""
Thin async HTTP client for the WordPress REST API.

Authenticates with an Application Password (Users -> Profile ->
Application Passwords, built into WordPress since 5.6) over HTTP Basic
auth. No plugin is needed on the site: everything goes through the
standard REST API under

    https://example.com/wp-json/

Only GET requests are retried on transport errors. Writes are never
retried, so a flaky connection cannot create a post twice.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30.0
DEFAULT_USER_AGENT = "wp-content-mcp/0.1.0 (+https://github.com/NickAldewereld/wp-content-mcp)"


class WordPressError(Exception):
    """Raised when WordPress answers with an HTTP error status."""

    def __init__(self, message: str, *, status: int = 0, code: str = "", data: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.data = data or {}


class WordPressClient:
    """Async client for the WordPress REST API."""

    def __init__(
        self,
        url: str | None = None,
        username: str | None = None,
        app_password: str | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        user_agent: str = DEFAULT_USER_AGENT,
        max_retries: int = 2,
    ) -> None:
        self.url = (url or os.environ.get("WP_URL") or "").rstrip("/")
        self.username = username or os.environ.get("WP_USERNAME")
        # WordPress shows app passwords in groups of four ("abcd efgh ..."); spaces are optional.
        self.app_password = (app_password or os.environ.get("WP_APP_PASSWORD") or "").replace(" ", "")
        missing = [
            name
            for name, val in (("WP_URL", self.url), ("WP_USERNAME", self.username), ("WP_APP_PASSWORD", self.app_password))
            if not val
        ]
        if missing:
            raise ValueError(
                "Missing WordPress credentials: " + ", ".join(missing) + ". Set the env vars or pass them to WordPressClient."
            )
        if not self.url.startswith("https://") and os.environ.get("WP_ALLOW_HTTP") not in ("1", "true", "yes"):
            raise ValueError("WP_URL must use https:// (the app password travels in every request). Set WP_ALLOW_HTTP=1 for local test sites.")

        self.api_base = self.url + "/wp-json/"
        self.timeout = timeout
        self.user_agent = user_agent
        self.max_retries = max_retries
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> "WordPressClient":
        self._ensure_client()
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        await self.close()

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self.timeout,
                auth=httpx.BasicAuth(self.username, self.app_password),
                headers={"User-Agent": self.user_agent},
            )
        return self._client

    async def send(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Send one request to `wp-json/<path>`; raise WordPressError on 4xx/5xx."""
        client = self._ensure_client()
        url = self.api_base + path.lstrip("/")
        attempt = 0
        while True:
            try:
                resp = await client.request(method.upper(), url, **kwargs)
                break
            except httpx.TransportError as e:
                attempt += 1
                if method.upper() != "GET" or attempt > self.max_retries:
                    raise
                logger.warning("WordPress transient error on %s (attempt %d): %s", path, attempt, e)
                await asyncio.sleep(0.5 * (2 ** (attempt - 1)))
        if resp.status_code >= 400:
            raise _error_from(resp)
        return resp

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        """Like `send`, but returns the decoded JSON body."""
        resp = await self.send(method, path, **kwargs)
        return resp.json() if resp.content else None

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


def _error_from(resp: httpx.Response) -> WordPressError:
    """Turn a WordPress error body ({code, message, data}) into a WordPressError."""
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    message = body.get("message") or f"HTTP {resp.status_code} from WordPress"
    return WordPressError(message, status=resp.status_code, code=body.get("code", ""), data=body.get("data"))
