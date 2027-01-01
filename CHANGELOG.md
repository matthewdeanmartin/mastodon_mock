# Changelog
All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]
### Added
- Python 3.15 support.

### Removed
- Container images are no longer published to GHCR. Build one from the `Dockerfile`.

## [0.9.0] - 2026-12-25
### Added
- Test clients against an experimental GoToSocial backend with `mastodon_mock serve --backend gotosocial --demo`. It runs on port 3001 with its own accounts, database, ULIDs, and paginated timelines.
- Run the same Python client tests against both servers with `MockServer()` and `MockServer(backend="gotosocial")`.

### Changed
- The Mastodon server now opens a product page at `/`. The bundled test client and moderation tools are called Mock Console and remain available at `/_ui/`.

### Fixed
- Mastodon 5 responses now include missing fields for application secret expiry, account attribution domains, instance settings, rule translations, and push subscriptions.
- Polling notification settings could cause concurrent requests to revoke a token, publish a post, or upload media to fail.

## [0.8.0] - 2026-11-29
### Added
- OAuth signup and server-side home feed filters for Mastodon 5.0 clients.

### Changed
- The default server now emulates Mastodon 5.0.0 (API level 12). The previous 4.7 line remains selectable.

### Fixed
- Streamed direct-message `conversation` events now match the conversations list for each participant: `accounts` lists everyone except that participant (the sender no longer appears in a conversation with themselves, and group recipients see every member), the status is shown from that participant's view, and the sender's copy is not unread.
- A conversation whose latest message is your own is no longer listed as unread to you.
- Edited posts now emit the Mastodon streaming event `status.update`.

## [0.7.0] - 2026-11-11
### Added
- Collections now support saving, editing, account membership, and notifications.

### Fixed
- Profile image descriptions are saved and returned by the API.
- Excluding direct messages no longer hides private posts that mention you.
- Corrected deleted-account visibility, invalid remote handles, and notification counts and IDs.

### Changed
- Updated Mastodon compatibility to 4.7.5 and 4.6.11.
- Requires Python 3.11 or newer; Python 3.10 is no longer supported.

## [0.6.1] - 2026-09-11
### Fixed
- Database upgrades resolve migrations from the installed package and honor the configured SQLite path.
- Generated asset and API URLs use the CLI listener's HTTP/HTTPS scheme, with an explicit proxy override.
- Corrected UI and deployment documentation, synchronized release metadata, and made local audit and documentation checks portable to Windows.
- OAuth `authorization_code` token exchange now rejects disabled/suspended accounts with 403 (previously only `/api/v1/_mock/login` enforced this).
- Test website surfaces explore page
- Test website retweets fixed
- Swagger docs page now groups endpoints by category
- Errors return correct schema now.

### Changed
- Restored the bundled lite UI to its pre-Mawkingbird scope; standalone product builds and publishing belong to the Mawkingbird repository.
- Refreshed npm dependencies within their existing version ranges and narrowed source-distribution UI inputs to exclude dependency trees and scratch files.

## [0.6.0] - 2026-06-20
### Added
- Seed data for more data types

### Fixed
- More endpoints have behavior
- 404 on colossal IDs instead of 500s.
- Docs match code again

## [0.5.0] - 2026-06-20
### Added
- OpenAPI contract comparison: `mastodon_mock compare-openapi` (and `make compare-openapi`) diffs the mock's published OpenAPI against the upstream Mastodon schema (`mastodon-openapi/dist/schema.json`), writing `spec/openapi_compare_report.md`. A reviewed allow-list (`tests/openapi/allowlist.py`) plus `tests/test_openapi_contract.py` turns this into a CI guard rail against contract drift. An "API Docs" link in the UI's More menu surfaces the always-served Swagger UI at `/docs`. See `spec/openapi_support.md` (Phases 1 & 2).
- OpenAPI contract fuzzing (opt-in): `make openapi-fuzz` (or `uv run pytest -m contract`) drives [Schemathesis](https://schemathesis.readthedocs.io/) at the running mock using the upstream schema as the oracle. Default mode guarantees the mock never 500s on the shared read-only surface; `CONTRACT_STRICT=1` additionally checks full response-shape conformance (the gap finder for Phase 4). Lives behind a `contract` extra/marker so the default suite stays fast. See `spec/openapi_support.md` (Phase 3).
- Automated drift detection: a weekly + per-PR `openapi-drift` GitHub Actions workflow clones the (untracked) upstream schema generator, runs the comparison, enforces the contract tests, and uploads the report. New contributor guide [`docs/extending/openapi-sync.md`](https://github.com/matthewdeanmartin/mastodon_mock/blob/main/docs/extending/openapi-sync.md) documents the whole OpenAPI sync workflow. See `spec/openapi_support.md` (Phase 5).

### Fixed
- Hardened pagination/limit handling against malformed query params (found by the new OpenAPI fuzzing): a non-numeric `max_id`/`min_id`/`since_id` no longer raises `ValueError` → HTTP 500 (the cursor is ignored, matching Mastodon), and an out-of-range `limit`/`offset` no longer overflows SQLite's 64-bit INTEGER → HTTP 500 (it's clamped). Affects timelines, search, trends, suggestions, conversations, account search, and the directory. New shared helpers `clamp_limit` / `clamp_offset` / `coerce_cursor` in `pagination.py`.
- Fixed layout of UI.
- Small perf improvements.

## [0.4.0] - 2026-06-19
### Fixed
- Conversation IDs were a hyphen-joined composite of participant account IDs instead of a real numeric status ID, breaking clients (e.g. mastui) that parse conversation IDs as integers.

### Added
- UI supports showing more features.

## [0.3.0] - 2026-06-18
### Added
- Support for python 3.10, 3.11, 3.12
- Websockets support
- More oauth login machinery

### Fixed
- Missing paging for some end points
- More missing endpoints
- Missing v1/v2 endpoints

## [0.2.0] - 2026-06-17
### Added
- More endpoints, SSE style streaming.
- More features visible via UI

## [0.1.0] - 2026-06-16
### Added
- Added UI
- Added bulk sample data generation

### Fixed
- Improved performance

## [0.0.1] - 2026-06-15
### Added
- Initial release of `mastodon_mock`, a stateful FastAPI + SQLite mock of the Mastodon REST API, driveable by real clients including Mastodon.py.
- Auth & apps: app registration, `client_credentials` and `refresh_token` OAuth grants, token revocation, self-service account creation, and OAuth server metadata.
- Accounts: profiles, `verify_credentials`, relationships, follow/unfollow, mute/block, and account search.
- Statuses: posting, editing, deleting, replies, context, reblogs, favourites, bookmarks, polls, scheduled statuses, and quotes.
- Timelines: home, public (with `local`/`remote` filters), hashtag, and list timelines, with cursor pagination and `Link` headers.
- Lists, content filters (v1 + v2), notifications (including grouped notifications), conversations, media upload/update, and instance metadata.
- `mastodon_mock serve` and `mastodon_mock db upgrade` CLI commands with TOML-based configuration and Alembic migrations.
- Admin / moderation API (`mastodon/admin.py`): account listing & moderation actions (enable/approve/reject/silence/suspend/sensitive/delete), reports (create + admin queue/assign/resolve/reopen), domain blocks/allows, email-domain & canonical-email blocks, IP blocks, and shaped stubs for admin trends/measures/dimensions/retention.
- Auth remains faked (no role enforcement), consistent with the project's non-goals.
- Hashtag follow/unfollow (`tag_follow`/`tag_unfollow`), `tag()` fetch, and a real `followed_tags` listing backed by a new `followed_tags` table.
- Featured hashtags: `featured_tag_create`/`featured_tag_delete`, the newer `tag_feature`/`tag_unfeature` aliases, `featured_tag_suggestions`, and `featured_tags` (own + per-account), backed by a new `featured_tags` table. `tag()` now reports `featuring`, and usage counts are derived from the account's statuses.
- Quote moderation (Mastodon 4.5+): `status_quote_revoke` (sets a quote's `state` to `revoked` and hides the quoted status) and `status_update_quote_approval_policy` (`public`/`followers`/`nobody`, forced to `nobody` for private/direct statuses). Statuses now expose `quote.state` and `quote_approval_policy`.
- Discovery surfaces now return realistic, data-derived content instead of empty stubs: instance `activity`/`peers`/`domain_blocks`, trending tags & statuses, follow suggestions, endorsements, featured tags (own + per-account) and followed tags. Custom emojis and translation languages return correctly-shaped static data, the notification policy includes `for_bots`, and the notification-requests family is fully wired. Shapes were validated against a live `mastodon.social`.
