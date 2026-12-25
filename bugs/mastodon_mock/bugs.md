# mastodon_mock bugs

## Writes fail with 500 "database is locked" during long client test runs

**Found:** 2026-12-03, by old_mastodon's browser suite (`npm run test:e2e`, ~288
Playwright tests, one worker, one mock started with
`serve-mock.py serve --config tests/fixtures/mastodon_mock.toml --in-memory --port 3199`).

Partway through the run, some write requests get a 500 and the server log shows:

```
sqlite3.OperationalError: database is locked
sqlalchemy.exc.OperationalError: (sqlite3.OperationalError) database is locked
```

Seen in two consecutive full runs (6 and 14 occurrences). The failing handlers
were all writes:

| Count | Handler |
|---|---|
| 3 | `routers/oauth.py` `oauth_revoke` (line 350, the `db.commit()`) |
| 2 | `routers/statuses.py` `post_status` / `_create_status_from_params` |
| 1 | `routers/push.py` `create_push_subscription` |
| 1 | `routers/media.py` `media_post` |

Every traceback passes through the same middleware chain
(`app.py` `_set_server_header` → `faults.py` `_apply_faults` →
`middleware.py` `_enforce_scopes`).

**What it looks like from a client:** a test revokes a token with
`POST /oauth/revoke`, gets a 500 it doesn't check, and the "revoked" token
then still works, so a post that should be refused with 401 succeeds. Other
symptoms: a media upload or a post silently missing, so a later assertion times
out.

**Why it probably happens:** `db/base.py` already backs `--in-memory` with a
temp-file SQLite using WAL and `busy_timeout = 5000`, with one connection per
thread. WAL still allows only one writer at a time. A write that waits longer
than 5 s for the write lock (behind another write, or while the machine is busy)
gets `SQLITE_BUSY`, and nothing retries it. In these runs the old_mastodon pages
keep streaming and polling connections open while the test makes its own API
calls, so writes regularly overlap.

**Not caused by:** parallel test workers (old_mastodon runs `workers: 1`), or
load on the machine. A third run with nothing else running (Docker stopped) still
had 10 `database is locked` errors and 7 failed tests (9.0 minutes, 292 tests).
It appeared as old_mastodon's suite grew from about 277 to 292 browser tests
(more sign-ins, streaming connections and writes), so it seems to depend on
volume. A first run with a Mastodon Docker stack alongside was slower (10.4 min)
and had 14.

**Impact:** medium for anyone using the mock as a test server. Failures look like
client bugs (a revoked token that still works, a missing post), are
order-dependent, and don't reproduce when the failing test runs alone.

**Options:**

1. Retry a write once or twice on `OperationalError: database is locked` (for
   example in the session/commit helper, or as middleware that replays the
   request), before returning 500.
2. Serialize writes inside the app (one process-wide lock around commits), so
   they queue instead of timing out in SQLite.
3. Raise `busy_timeout` (e.g. 15–30 s). It's cheap, but only makes the failure
   rarer.
4. Answer `503` with `Retry-After` instead of `500`, so clients and test helpers
   can tell "try again" from a real server error.

Not decided. old_mastodon is working around it on its side (don't run the Docker
rehearsal during the browser suite; consider checking the revoke response in its
tests).

## Seeded access tokens have no OAuth app, so `GET /api/v1/apps/verify_credentials` is 401

**Found:** 2026-12-07, by good_bot's harness (`mastodon_mock@0.8.0` via `uvx`, seeded with
`[[seed.accounts]] ... access_token = "tok_a_me"`).

**Repro:**

```bash
uvx mastodon_mock@0.8.0 serve --config seed.toml --in-memory --port 3101
curl -H "Authorization: Bearer tok_a_me" http://127.0.0.1:3101/api/v1/accounts/verify_credentials  # 200
curl -H "Authorization: Bearer tok_a_me" http://127.0.0.1:3101/api/v1/apps/verify_credentials      # 401
```

**Actual:** `db/seed.py` `_ensure_token` creates an `OAuthToken` with `app_id = None` and
hard-coded scopes `["read", "write", "follow", "push"]`. `routers/oauth.py`
`app_verify_credentials` then answers 401 "The access token is invalid", because the
token has no app.

**Expected (real Mastodon 4.3+ and 5.x):** every user token belongs to an application.
`GET /api/v1/apps/verify_credentials` returns that Application, including `scopes`
(added in 4.3.0; the same release removed the need for the `read` scope to call it).
A token that works on `accounts/verify_credentials` never 401s on
`apps/verify_credentials`.

**Why it matters:** clients that check what a token is allowed to do before storing it
(good_bot refuses any token whose app holds more than it needs, e.g. `write:statuses`)
can't use seeded tokens at all. They fail closed as "scopes unverifiable", so tests
have to fall back to a full authorization-code flow for every account.

**Suggested fix:**

- Seed a default app (e.g. name `mastodon_mock seed`) and attach every seeded token to it.
- Let a seed account choose its token's scopes, defaulting to today's
  `["read", "write", "follow", "push"]`, e.g.
  `[[seed.accounts]] access_token = "tok" scopes = ["read:accounts", "write:lists"]`.
  Either give each distinct scope set its own seed app, or allow an optional `app = "name"`
  that references a `[[seed.apps]]` table (`name`, `scopes`, `redirect_uris`).
- `apps/verify_credentials` should then return that app with `scopes` and `redirect_uris`.

**Workaround in good_bot:** the integration suite gets every connected account's token
through the mock's authorization-code + PKCE flow (`POST /oauth/authorize` with
`username`, then `/oauth/token`). Seeded tokens are still used for sign-in and fixture
smoke tests.
