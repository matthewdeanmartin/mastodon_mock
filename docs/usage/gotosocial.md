# Test a client against GoToSocial

Run the experimental GoToSocial backend alongside the default Mastodon mock.
Use two terminals with the package installed. From a source checkout, prefix
each command with `uv run`.

```sh
mastodon_mock serve --backend mastodon --in-memory --demo --port 3000
```

```sh
mastodon_mock serve --backend gotosocial --in-memory --demo --port 3001
```

Point the client at [the GoToSocial mock](http://127.0.0.1:3001/). The
[local API explorer](http://127.0.0.1:3001/docs) lists implemented routes.
Use **Alice** in the mock OAuth chooser, or supply the token `gts_alice`
directly. The test server accepts no real user passwords. Keep it on a
trusted local interface. Anyone who can reach it can use the test accounts
and reset the database.

| User | Bearer token | Initial relationships |
| --- | --- | --- |
| alice | `gts_alice` | Follows Bob |
| bob | `gts_bob` | Follows Alice |
| carol | `gts_carol` | Follows nobody |

All three accounts exist without `--demo`. With it, 48 posts share a
timestamp and have distinct, ordered IDs. This exposes clients that sort
or deduplicate by date. Try going backward two pages, creating another
post, and following the previous-page link.

```sh
curl -i -H "Authorization: Bearer gts_alice" "http://127.0.0.1:3001/api/v1/timelines/home?limit=3"
```

## One test, two servers

Install the test extra for Mastodon.py. The following test uses the same
client calls on both backends. Each run gets a new port and a clean database.

```python
import pytest
from mastodon_mock.testing import MockServer


@pytest.mark.parametrize("backend", ["mastodon", "gotosocial"])
def test_reply(backend):
    with MockServer(backend=backend) as server:
        alice = server.client("alice")
        bob = server.client("bob")
        bob.account_follow(alice.account_verify_credentials().id)
        original = alice.status_post("Anyone there?")
        assert original.id in [post.id for post in bob.timeline_home()]
        reply = bob.status_post("Yes!", in_reply_to_id=original.id)
        assert alice.status(reply.id).in_reply_to_id == original.id
```

Keep IDs opaque at every step. A client that parses `original.id` as an integer
can pass on Mastodon and fail immediately on GoToSocial. Other useful checks
include the following.

- Discover the server through `/.well-known/nodeinfo`. Follow the advertised
  links. The GoToSocial version is independent of Mastodon's API version.
- Test an account domain different from the API host with
  `--account-domain people.example`. Set `--domain host:port` for the
  client-facing address when forwarding ports.
- Read the home and public timelines with and without credentials. Both require
  a token here. Read notifications at `/api/v1/notifications`. A client assuming
  grouped v2 notifications must handle a 404.
- Post `{"status":"**Local**","content_type":"text/markdown","local_only":true}`
  to `/api/v1/statuses`. Check the rendered HTML, local-only flag and interaction
  policy. The flag is omitted for ordinary posts. GoToSocial status URLs include
  `/@user/statuses/` before the ID.
- Try a read-only OAuth grant. Posting should return 403. Compare the private
  `source` on credential verification with the public view of the same user.

## Storage and reset

The default is in memory. Use `--database gts.sqlite` to persist changes. Demo
data is inserted only when initializing a new database or resetting the instance.
`POST /api/v1/_mock/reset` restores the selected seed and invalidates registered
apps and issued tokens. It also deletes posts and actions **in that instance**.
Use separate files for each backend. GoToSocial ignores automatic Mastodon TOML
discovery and rejects an explicit Mastodon `--config`.

For in-process tests, import `Config` and `create_app` from
`mastodon_mock.backends.gotosocial` and use a FastAPI `TestClient` context
manager so startup and shutdown own the SQLite connection.

## Scope of the experiment

The reference is [GoToSocial v0.22.6](https://codeberg.org/superseriousbusiness/gotosocial/src/tag/v0.22.6).
The mock implements a subset of its client API.

| Area | Available |
| --- | --- |
| Discovery | NodeInfo 2.0 and 2.1, instance v1 and v2, preferences, empty rules and emoji lists |
| OAuth | App registration, local account chooser, authorization code, optional S256 check, client credentials, scope checks and revocation |
| Accounts | Verify, lookup, public profile, relationships, follow and unfollow |
| Posts | Plain text and basic Markdown, replies, context, deletion, visibility, local-only flags and default interaction policies |
| Reading | Home, public and account timelines, action-based favourite and bookmark cursors, basic local account and own-post search |
| Activity | Follow, favourite and mention notifications, read, filter and clear |

This is a local simulation. Login uses a simplified consent form. Scope handling,
Markdown rendering, mentions, search and visibility are approximations. Instance
metadata includes representative upstream limits and URLs even where the mock
does not implement the corresponding service. Media, polls, scheduled posts and
custom policies are rejected. Boosts, edits, moderation, federation, streaming,
push delivery and Mock Console are outside this backend. A missing route alone
does not establish that a real GoToSocial server lacks that feature.

The offline tests compare selected fields and error responses to a sanitized
capture in `tests/gotosocial_reference.json`. Run them with
`uv run pytest tests/test_gotosocial.py tests/test_gotosocial_client.py`.
The existing Mastodon OpenAPI snapshots and drift checks apply to Mastodon only.
