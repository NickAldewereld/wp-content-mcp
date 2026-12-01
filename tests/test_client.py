"""Tests for WordPressClient against a respx-mocked REST API."""

from __future__ import annotations

import base64

import httpx
import pytest
import respx

from wp_content_mcp.client import WordPressClient, WordPressError


def test_init_uses_env_and_strips_spaces() -> None:
    c = WordPressClient()
    assert c.api_base == "https://example.com/wp-json/"
    assert c.app_password == "abcdefghijklmnop"


def test_init_missing_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WP_APP_PASSWORD")
    with pytest.raises(ValueError, match="WP_APP_PASSWORD"):
        WordPressClient()


def test_init_refuses_plain_http() -> None:
    with pytest.raises(ValueError, match="https"):
        WordPressClient(url="http://example.com")


def test_init_allows_http_when_opted_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WP_ALLOW_HTTP", "1")
    assert WordPressClient(url="http://localhost:8080").api_base == "http://localhost:8080/wp-json/"


@respx.mock
async def test_request_sends_basic_auth(api: str) -> None:
    route = respx.get(api + "wp/v2/posts").respond(200, json=[])
    async with WordPressClient() as c:
        assert await c.request("GET", "wp/v2/posts") == []
    expected = base64.b64encode(b"editor:abcdefghijklmnop").decode()
    assert route.calls.last.request.headers["Authorization"] == f"Basic {expected}"


@respx.mock
async def test_error_body_becomes_wordpress_error(api: str) -> None:
    respx.get(api + "wp/v2/posts/9").respond(404, json={"code": "rest_post_invalid_id", "message": "Invalid post ID.", "data": {"status": 404}})
    async with WordPressClient() as c:
        with pytest.raises(WordPressError) as exc:
            await c.request("GET", "wp/v2/posts/9")
    assert exc.value.status == 404
    assert exc.value.code == "rest_post_invalid_id"
    assert str(exc.value) == "Invalid post ID."


@respx.mock
async def test_non_json_error_body(api: str) -> None:
    respx.get(api + "wp/v2/posts").respond(502, text="<html>Bad gateway</html>")
    async with WordPressClient() as c:
        with pytest.raises(WordPressError, match="HTTP 502"):
            await c.request("GET", "wp/v2/posts")


@respx.mock
async def test_get_is_retried_on_transport_error(api: str) -> None:
    route = respx.get(api + "wp/v2/posts").mock(side_effect=[httpx.ConnectError("boom"), httpx.Response(200, json=[])])
    async with WordPressClient() as c:
        assert await c.request("GET", "wp/v2/posts") == []
    assert route.call_count == 2


@respx.mock
async def test_post_is_never_retried(api: str) -> None:
    route = respx.post(api + "wp/v2/posts").mock(side_effect=httpx.ConnectError("boom"))
    async with WordPressClient() as c:
        with pytest.raises(httpx.ConnectError):
            await c.request("POST", "wp/v2/posts", json={"title": "x"})
    assert route.call_count == 1
