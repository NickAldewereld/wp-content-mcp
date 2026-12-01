# Changelog

All notable changes to this project are documented here.

## [0.1.0] - 2026-12-01

Initial release.

- Async client for the WordPress REST API (Application Password auth,
  https enforced, GET-only retries, WordPress error bodies surfaced).
- MCP tools: `whoami`, `list_posts`, `get_post`, `create_post`,
  `update_post`, `replace_text`, `trash_post`, `list_terms`,
  `upload_media`, and a generic `wp_request` escape hatch.
- New content is a draft unless published explicitly; categories/tags by
  name (created when missing); uploads restricted to media/document types.
