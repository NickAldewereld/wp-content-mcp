"""Tests for the MCP tool layer against a respx-mocked REST API."""

from __future__ import annotations

import json

import pytest
import respx

from wp_content_mcp import server


def _unwrap(tool_obj):
    """FastMCP tools may be either raw callables or wrappers with .fn / .func."""
    for attr in ("fn", "func", "__wrapped__"):
        inner = getattr(tool_obj, attr, None)
        if callable(inner):
            return inner
    if callable(tool_obj):
        return tool_obj
    raise TypeError(f"Cannot unwrap tool: {tool_obj!r}")


def _post(**overrides):
    post = {
        "id": 12, "type": "post", "status": "draft", "slug": "hallo", "link": "https://example.com/?p=12",
        "date": "2026-12-01T10:00:00", "modified": "2026-12-01T10:00:00",
        "title": {"raw": "Hallo &amp; welkom", "rendered": "Hallo &amp; welkom"},
        "content": {"raw": "<p>Wij zijn open van 9 tot 5.</p>"},
        "excerpt": {"raw": "", "rendered": ""}, "categories": [], "tags": [], "featured_media": 0,
    }
    return {**post, **overrides}


def _sent_json(route):
    return json.loads(route.calls.last.request.content)


@pytest.fixture(autouse=True)
def _reset_client():
    server._client = None
    yield
    server._client = None


@respx.mock
async def test_list_posts_summarises_and_reports_total(api: str) -> None:
    route = respx.get(api + "wp/v2/pages").respond(200, json=[_post()], headers={"X-WP-Total": "37"})
    out = json.loads(await _unwrap(server.list_posts)(post_type="pages", search="open"))
    assert out["total"] == 37
    assert out["items"][0] == {**{k: _post()[k] for k in ("id", "type", "status", "slug", "link", "date", "modified")}, "title": "Hallo & welkom"}
    assert route.calls.last.request.url.params["search"] == "open"


async def test_invalid_post_type_is_rejected() -> None:
    out = json.loads(await _unwrap(server.list_posts)(post_type="../users"))
    assert out["code"] == "invalid_post_type"


@respx.mock
async def test_get_post_returns_raw_content(api: str) -> None:
    respx.get(api + "wp/v2/posts/12").respond(200, json=_post())
    out = json.loads(await _unwrap(server.get_post)(12))
    assert out["content"] == "<p>Wij zijn open van 9 tot 5.</p>"


@respx.mock
async def test_create_post_defaults_to_draft_and_resolves_terms(api: str) -> None:
    respx.get(api + "wp/v2/categories").respond(200, json=[{"id": 3, "name": "Nieuws &amp; updates"}])
    respx.get(api + "wp/v2/tags").respond(200, json=[])
    respx.post(api + "wp/v2/tags").respond(201, json={"id": 8, "name": "openingstijden"})
    route = respx.post(api + "wp/v2/posts").respond(201, json=_post())
    out = json.loads(await _unwrap(server.create_post)("Hallo", "<p>x</p>", categories=["nieuws & updates"], tags=["openingstijden", 5]))
    body = _sent_json(route)
    assert out["status"] == "success"
    assert body["status"] == "draft"
    assert body["categories"] == [3]
    assert body["tags"] == [8, 5]
    assert "excerpt" not in body


@respx.mock
async def test_term_exists_race_uses_existing_id(api: str) -> None:
    respx.get(api + "wp/v2/tags").respond(200, json=[])
    respx.post(api + "wp/v2/tags").respond(400, json={"code": "term_exists", "message": "exists", "data": {"term_id": 42}})
    route = respx.post(api + "wp/v2/posts").respond(201, json=_post())
    await _unwrap(server.create_post)("Hallo", "<p>x</p>", tags=["seo"])
    assert _sent_json(route)["tags"] == [42]


@respx.mock
async def test_update_post_only_sends_given_fields(api: str) -> None:
    route = respx.post(api + "wp/v2/posts/12").respond(200, json=_post(status="publish"))
    out = json.loads(await _unwrap(server.update_post)(12, status="publish"))
    assert _sent_json(route) == {"status": "publish"}
    assert out["status"] == "success"


@respx.mock
async def test_replace_text_edits_one_passage(api: str) -> None:
    respx.get(api + "wp/v2/posts/12").respond(200, json=_post())
    route = respx.post(api + "wp/v2/posts/12").respond(200, json=_post())
    out = json.loads(await _unwrap(server.replace_text)(12, "9 tot 5", "8 tot 6"))
    assert out["replaced"] == 1
    assert _sent_json(route) == {"content": "<p>Wij zijn open van 8 tot 6.</p>"}


@respx.mock
async def test_replace_text_refuses_missing_or_ambiguous(api: str) -> None:
    respx.get(api + "wp/v2/posts/12").respond(200, json=_post(content={"raw": "<p>a</p><p>a</p>"}))
    route = respx.post(api + "wp/v2/posts/12")
    missing = json.loads(await _unwrap(server.replace_text)(12, "b", "c"))
    ambiguous = json.loads(await _unwrap(server.replace_text)(12, "a", "c"))
    assert "not found" in missing["message"]
    assert "2 times" in ambiguous["message"]
    assert not route.called


@respx.mock
async def test_trash_post_does_not_force(api: str) -> None:
    route = respx.delete(api + "wp/v2/posts/12").respond(200, json=_post(status="trash"))
    out = json.loads(await _unwrap(server.trash_post)(12))
    assert out["status"] == "success"
    assert "force" not in route.calls.last.request.url.params


@respx.mock
async def test_upload_media_sets_headers_and_alt(api: str, tmp_path) -> None:
    image = tmp_path / "logo.png"
    image.write_bytes(b"\x89PNG")
    upload = respx.post(api + "wp/v2/media").respond(201, json={"id": 77, "source_url": "https://example.com/logo.png"})
    respx.post(api + "wp/v2/media/77").respond(200, json={"id": 77, "source_url": "https://example.com/logo.png", "alt_text": "Logo"})
    out = json.loads(await _unwrap(server.upload_media)(str(image), alt_text="Logo"))
    sent = upload.calls.last.request
    assert sent.headers["Content-Type"] == "image/png"
    assert 'filename="logo.png"' in sent.headers["Content-Disposition"]
    assert out == {"status": "success", "id": 77, "url": "https://example.com/logo.png", "alt_text": "Logo"}


async def test_upload_media_refuses_non_media_files(tmp_path) -> None:
    key = tmp_path / "id_rsa"
    key.write_text("secret")
    out = json.loads(await _unwrap(server.upload_media)(str(key)))
    assert out["status"] == "error"


@respx.mock
async def test_whoami_reports_capabilities(api: str) -> None:
    respx.get(api).respond(200, json={"name": "Bakkerij", "description": "", "url": "https://example.com"})
    respx.get(api + "wp/v2/users/me").respond(
        200, json={"name": "Editor", "roles": ["editor"], "capabilities": {"edit_posts": True, "publish_posts": True, "manage_options": True}}
    )
    out = json.loads(await _unwrap(server.whoami)())
    assert out["site"]["name"] == "Bakkerij"
    assert out["can"] == ["edit_posts", "publish_posts"]


@respx.mock
async def test_errors_are_returned_not_raised(api: str) -> None:
    respx.post(api + "wp/v2/posts").respond(403, json={"code": "rest_cannot_create", "message": "Sorry, you are not allowed."})
    out = json.loads(await _unwrap(server.create_post)("x", "y"))
    assert out == {"status": "error", "http_status": 403, "code": "rest_cannot_create", "message": "Sorry, you are not allowed."}


@respx.mock
async def test_not_logged_in_gets_hint(api: str) -> None:
    respx.get(api).respond(401, json={"code": "rest_not_logged_in", "message": "You are not currently logged in."})
    out = json.loads(await _unwrap(server.whoami)())
    assert out["hint"] == server.NOT_LOGGED_IN_HINT


@pytest.mark.parametrize("params, body", [({"force": "true"}, None), (None, {"force": True}), ({"force": 1}, None)])
async def test_wp_request_refuses_force_delete(params, body) -> None:
    out = json.loads(await _unwrap(server.wp_request)("DELETE", "wp/v2/media/5", params=params, body=body))
    assert out["code"] == "force_not_allowed"
