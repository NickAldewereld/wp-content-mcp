"""
WordPress content MCP server.

Exposes everyday content work on a WordPress site as MCP tools: find,
read, write and edit posts and pages, manage categories/tags and upload
images. Talks to the standard REST API, so nothing needs to be installed
on the site.

Design notes:
  * New content is created as a draft unless `status="publish"` is passed
    explicitly, so the assistant cannot publish by accident.
  * `replace_text` edits one passage in place instead of resending the
    whole post. That keeps block markup intact and is how most "change
    this sentence" requests should be handled.
  * Categories and tags are passed by name; missing ones are created.
  * `upload_media` only accepts media/document file types, so a prompt
    injected into site content cannot make the assistant upload e.g. an
    SSH key from the local disk.
  * `wp_request` is the escape hatch for any other REST endpoint.
"""

from __future__ import annotations

import html
import json
import logging
import mimetypes
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import quote

from mcp.server.fastmcp import FastMCP

from .client import WordPressClient, WordPressError

logger = logging.getLogger("wp-content-mcp")

# Single client for the lifetime of the server process, created lazily so
# importing this module (e.g. for tests) doesn't require credentials.
_client: WordPressClient | None = None

UPLOAD_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".svg", ".pdf", ".mp4", ".webm", ".mp3", ".m4a"}
_REST_BASE = re.compile(r"^[a-z0-9_-]+$")
_TAGS = re.compile(r"<[^>]+>")


@asynccontextmanager
async def _lifespan(_server: FastMCP) -> AsyncIterator[None]:
    global _client
    try:
        yield
    finally:
        if _client is not None:
            await _client.close()
            _client = None


mcp = FastMCP(
    "wordpress",
    instructions=(
        "Tools for managing content on a WordPress site: blog posts, news, pages, "
        "categories, tags and images. Content is HTML (<h2>, <p>, <ul>, <a>, ...). "
        "New posts are drafts unless the user explicitly asks to publish. "
        "To change part of an existing text, use `replace_text` rather than "
        "rewriting the whole post with `update_post`. Use `wp_request` for any "
        "other endpoint of the WordPress REST API (paths relative to /wp-json/)."
    ),
    lifespan=_lifespan,
)


def _get_client() -> WordPressClient:
    global _client
    if _client is None:
        _client = WordPressClient()
    return _client


def _result(data: Any) -> str:
    """Serialise tool output. MCP returns text; JSON keeps it round-trippable."""
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


NOT_LOGGED_IN_HINT = (
    "WordPress ignored the credentials. Check WP_USERNAME and WP_APP_PASSWORD; if they are right, "
    "the web server or a security plugin is stripping the Authorization header."
)


def _error(e: WordPressError) -> str:
    out = {"status": "error", "http_status": e.status, "code": e.code, "message": str(e)}
    if e.code == "rest_not_logged_in":
        out["hint"] = NOT_LOGGED_IN_HINT
    return _result(out)


def _rest_base(post_type: str) -> str:
    if not _REST_BASE.match(post_type):
        raise WordPressError(f"Invalid post_type {post_type!r}; use e.g. 'posts' or 'pages'.", code="invalid_post_type")
    return post_type


def _text(field: Any) -> str:
    """Plain text from a REST field that may be {'rendered': ..., 'raw': ...}."""
    value = field.get("raw", field.get("rendered", "")) if isinstance(field, dict) else field or ""
    return html.unescape(_TAGS.sub("", value)).strip()


def _summary(post: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "type", "status", "slug", "link", "date", "modified")
    return {**{k: post.get(k) for k in keys}, "title": _text(post.get("title"))}


# --------------------------------------------------------------------------
# Posts and pages
# --------------------------------------------------------------------------


@mcp.tool()
async def list_posts(
    post_type: str = "posts",
    search: str | None = None,
    status: str = "any",
    per_page: int = 20,
    page: int = 1,
) -> str:
    """Find posts or pages, newest first.

    Args:
        post_type: "posts" (blog/news) or "pages", or the REST base of a custom post type.
        search: Optional search term (matches title and content).
        status: "any" (default), "publish", "draft", "pending", "private" or "future".
        per_page: Results per page, max 100.
        page: Page number, starting at 1.
    """
    params: dict[str, Any] = {"status": status, "per_page": min(per_page, 100), "page": page, "context": "edit"}
    if search:
        params["search"] = search
    try:
        resp = await _get_client().send("GET", f"wp/v2/{_rest_base(post_type)}", params=params)
    except WordPressError as e:
        return _error(e)
    items = [_summary(p) for p in resp.json()]
    return _result({"total": int(resp.headers.get("X-WP-Total", len(items))), "page": page, "items": items})


@mcp.tool()
async def get_post(post_id: int, post_type: str = "posts") -> str:
    """Read one post or page, including its raw (editable) content.

    Returns title, content (HTML/block markup as stored), excerpt, status,
    link, category and tag ids, and featured image id.
    """
    try:
        post = await _get_client().request("GET", f"wp/v2/{_rest_base(post_type)}/{post_id}", params={"context": "edit"})
    except WordPressError as e:
        return _error(e)
    return _result(
        {
            **_summary(post),
            "content": (post.get("content") or {}).get("raw", ""),
            "excerpt": _text(post.get("excerpt")),
            "categories": post.get("categories", []),
            "tags": post.get("tags", []),
            "featured_media": post.get("featured_media"),
        }
    )


async def _term_id(taxonomy: str, name: str | int) -> int:
    """Return the id of the category/tag called `name`, creating it if missing."""
    if isinstance(name, int):
        return name
    client = _get_client()
    found = await client.request("GET", f"wp/v2/{taxonomy}", params={"search": name, "per_page": 100})
    match = next((t["id"] for t in found if html.unescape(t["name"]).lower() == name.lower()), None)
    if match is not None:
        return match
    try:
        return (await client.request("POST", f"wp/v2/{taxonomy}", json={"name": name}))["id"]
    except WordPressError as e:
        if e.code == "term_exists":
            return e.data["term_id"]
        raise


async def _build_fields(categories: list[str | int] | None, tags: list[str | int] | None, **fields: Any) -> dict[str, Any]:
    body = {k: v for k, v in fields.items() if v is not None}
    if categories is not None:
        body["categories"] = [await _term_id("categories", c) for c in categories]
    if tags is not None:
        body["tags"] = [await _term_id("tags", t) for t in tags]
    return body


@mcp.tool()
async def create_post(
    title: str,
    content: str,
    post_type: str = "posts",
    status: str = "draft",
    excerpt: str | None = None,
    slug: str | None = None,
    categories: list[str | int] | None = None,
    tags: list[str | int] | None = None,
    featured_media: int | None = None,
    date: str | None = None,
) -> str:
    """Create a blog post, news item or page. Saved as a DRAFT by default.

    Args:
        title: The title.
        content: The body as HTML (<h2>, <p>, <ul>, <a>, <img>, ...).
        post_type: "posts" (default) or "pages".
        status: "draft" (default), "publish" (only when the user asks to publish),
            "pending" (for review), "private", or "future" together with `date`.
        excerpt: Short summary; many themes and SEO plugins use it as the description.
        slug: URL part, e.g. "nieuwe-openingstijden". Derived from the title if omitted.
        categories: Category names (or ids). Missing categories are created. Posts only.
        tags: Tag names (or ids). Missing tags are created. Posts only.
        featured_media: Image id from `upload_media` to use as featured image.
        date: Publish date in site time, ISO 8601 (e.g. "2026-12-15T09:00:00").
    """
    try:
        body = await _build_fields(
            categories, tags, title=title, content=content, status=status,
            excerpt=excerpt, slug=slug, featured_media=featured_media, date=date,
        )
        post = await _get_client().request("POST", f"wp/v2/{_rest_base(post_type)}", json=body)
    except WordPressError as e:
        return _error(e)
    return _result({"status": "success", "post": _summary(post)})


@mcp.tool()
async def update_post(
    post_id: int,
    post_type: str = "posts",
    title: str | None = None,
    content: str | None = None,
    status: str | None = None,
    excerpt: str | None = None,
    slug: str | None = None,
    categories: list[str | int] | None = None,
    tags: list[str | int] | None = None,
    featured_media: int | None = None,
    date: str | None = None,
) -> str:
    """Change fields of an existing post or page. Only the fields you pass change.

    `content` replaces the WHOLE body; to change a sentence or paragraph use
    `replace_text` instead. `categories`/`tags` replace the current list.
    Set status="publish" to publish a draft (only when the user asks).
    """
    try:
        body = await _build_fields(
            categories, tags, title=title, content=content, status=status,
            excerpt=excerpt, slug=slug, featured_media=featured_media, date=date,
        )
        post = await _get_client().request("POST", f"wp/v2/{_rest_base(post_type)}/{post_id}", json=body)
    except WordPressError as e:
        return _error(e)
    return _result({"status": "success", "post": _summary(post)})


@mcp.tool()
async def replace_text(post_id: int, find: str, replace: str, post_type: str = "posts", replace_all: bool = False) -> str:
    """Replace a passage in the content of a post or page, leaving the rest untouched.

    Args:
        post_id: The post or page id.
        find: Exact text to find in the stored content (as returned by `get_post`).
        replace: The new text (HTML allowed).
        post_type: "posts" (default) or "pages".
        replace_all: Replace every occurrence. By default `find` must occur exactly once.
    """
    client = _get_client()
    try:
        path = f"wp/v2/{_rest_base(post_type)}/{post_id}"
        post = await client.request("GET", path, params={"context": "edit"})
        content = (post.get("content") or {}).get("raw", "")
        count = content.count(find)
        if count == 0 or (count > 1 and not replace_all):
            hint = "not found; call get_post and copy the text exactly" if count == 0 else f"found {count} times; add more surrounding text or set replace_all"
            return _result({"status": "error", "message": f"`find` {hint}."})
        post = await client.request("POST", path, json={"content": content.replace(find, replace)})
    except WordPressError as e:
        return _error(e)
    return _result({"status": "success", "replaced": count, "post": _summary(post)})


@mcp.tool()
async def trash_post(post_id: int, post_type: str = "posts") -> str:
    """Move a post or page to the trash (recoverable in wp-admin for 30 days)."""
    try:
        post = await _get_client().request("DELETE", f"wp/v2/{_rest_base(post_type)}/{post_id}")
    except WordPressError as e:
        return _error(e)
    return _result({"status": "success", "post": _summary(post)})


# --------------------------------------------------------------------------
# Categories, tags and media
# --------------------------------------------------------------------------


@mcp.tool()
async def list_terms(taxonomy: str = "categories", search: str | None = None) -> str:
    """List categories or tags with their id, name, slug and post count.

    Args:
        taxonomy: "categories" (default) or "tags".
        search: Optional search term.
    """
    params: dict[str, Any] = {"per_page": 100, "orderby": "count", "order": "desc"}
    if search:
        params["search"] = search
    try:
        terms = await _get_client().request("GET", f"wp/v2/{_rest_base(taxonomy)}", params=params)
    except WordPressError as e:
        return _error(e)
    return _result([{"id": t["id"], "name": html.unescape(t["name"]), "slug": t["slug"], "count": t["count"]} for t in terms])


@mcp.tool()
async def upload_media(file_path: str, alt_text: str | None = None, title: str | None = None) -> str:
    """Upload a local image, video, audio file or PDF to the media library.

    Use the returned id as `featured_media`, or the returned url in post content.

    Args:
        file_path: Path to a local file (jpg, png, gif, webp, avif, svg, pdf, mp4, webm, mp3, m4a).
        alt_text: Description of the image for screen readers and search engines.
        title: Media title; defaults to the file name.
    """
    path = Path(file_path).expanduser()
    if path.suffix.lower() not in UPLOAD_EXTENSIONS:
        return _result({"status": "error", "message": f"Only these file types can be uploaded: {', '.join(sorted(UPLOAD_EXTENSIONS))}."})
    if not path.is_file():
        return _result({"status": "error", "message": f"File not found: {path}"})
    headers = {
        "Content-Type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        "Content-Disposition": f'attachment; filename="{quote(path.name)}"',
    }
    client = _get_client()
    try:
        media = await client.request("POST", "wp/v2/media", content=path.read_bytes(), headers=headers)
        extra = {k: v for k, v in (("alt_text", alt_text), ("title", title)) if v}
        if extra:
            media = await client.request("POST", f"wp/v2/media/{media['id']}", json=extra)
    except WordPressError as e:
        return _error(e)
    return _result({"status": "success", "id": media["id"], "url": media.get("source_url"), "alt_text": media.get("alt_text")})


# --------------------------------------------------------------------------
# Escape hatch and diagnostics
# --------------------------------------------------------------------------


def _refuse_force(*payloads: dict[str, Any] | None) -> None:
    if any(str((p or {}).get("force", "")).lower() in ("1", "true", "yes") for p in payloads):
        raise WordPressError("Permanent delete (force=true) is not allowed; use trash_post, WordPress keeps it 30 days.", code="force_not_allowed")


@mcp.tool()
async def wp_request(method: str, path: str, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None) -> str:
    """Call any WordPress REST API endpoint directly.

    Args:
        method: "GET", "POST", "PUT", "PATCH" or "DELETE".
        path: Path below /wp-json/, e.g. "wp/v2/users", "wp/v2/settings", "wp/v2/comments".
        params: Query-string parameters.
        body: JSON body for writes.

    Permanent deletes (force=true) are refused: deleting goes through the trash.
    """
    try:
        _refuse_force(params, body)
        data = await _get_client().request(method, path, params=params, json=body)
    except WordPressError as e:
        return _error(e)
    return _result(data)


@mcp.tool()
async def whoami() -> str:
    """Check the connection: site name, logged-in user, roles and what they may do."""
    client = _get_client()
    try:
        site = await client.request("GET", "", params={"_fields": "name,description,url"})
        user = await client.request("GET", "wp/v2/users/me", params={"context": "edit"})
    except WordPressError as e:
        return _error(e)
    caps = user.get("capabilities", {})
    wanted = ("edit_posts", "publish_posts", "edit_pages", "publish_pages", "upload_files", "manage_categories")
    return _result({"site": site, "user": user.get("name"), "roles": user.get("roles", []), "can": [c for c in wanted if caps.get(c)]})


def run() -> None:
    """Entrypoint: start the MCP server over stdio."""
    mcp.run()
