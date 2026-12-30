# Changelog

All notable changes to this project are documented here.

## [0.1.1] - 2026-12-30

### Added
- Listed in the official MCP Registry as `io.github.NickAldewereld/wp-content-mcp` (`server.json`, ownership marker in the README, publish step in the release workflow).

### Changed
- `wp_request` refuses permanent deletes (`force=true` in params or body). Deleting always goes through the trash, where WordPress keeps items for 30 days.

## [0.1.0] - 2026-12-01

Initial release.

- Async client for the WordPress REST API (Application Password auth,
  https enforced, GET-only retries, WordPress error bodies surfaced).
- MCP tools: `whoami`, `list_posts`, `get_post`, `create_post`,
  `update_post`, `replace_text`, `trash_post`, `list_terms`,
  `upload_media`, and a generic `wp_request` escape hatch.
- New content is a draft unless published explicitly; categories/tags by
  name (created when missing); uploads restricted to media/document types.
