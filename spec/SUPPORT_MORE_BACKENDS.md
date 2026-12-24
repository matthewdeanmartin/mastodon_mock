# Supporting more Mastodon-compatible backends

## Implementation status, 24 December 2026

The [experimental GoToSocial backend](../docs/usage/gotosocial.md) implements the
first client workflows in this proposal. The initial source review below used
the development branch. Implementation checks used the pinned release
`v0.22.6` at `bca68fa222c9940e3c1b66dc1e356fda8c058b35`. The reference was
built with the debug testrig and SQLite, running on loopback under Linux.
The testrig identifies itself as `0.0.0-testrig`. The mock reports the release
version so that client feature detection sees a realistic version.

The same Mastodon.py client verified credentials, created a post and reply,
read the thread and home timeline, and deleted both posts against that running
reference and the mock. Registration, app grants and error cases were probed
over HTTP. The mock's simplified authorization chooser and S256 checks are
covered locally. A real interactive sign-in was not part of the comparison.

The backend owns its SQLite schema and transaction lifecycle directly through
`sqlite3`. It needs no ORM or Mastodon migrations. It reserves SQLite application
ID `0x475453` and schema revision 1. Its offline contract currently consists of
selected behavior and response shapes in `tests/gotosocial_reference.json`.
Full Swagger drift automation and wider interoperability testing remain future work.

## Recommendation

Build a narrow GoToSocial backend first. Ship it in the same wheel and container as
Mastodon Mock. Keep one executable and one release process. Select exactly one
backend per server process. A client developer can run the same integration suite
against several processes with different ports and independent state.

The payoff is catching client assumptions that succeed against every Mastodon
version. For example, a client might parse a status ID as an integer, reconstruct
a pagination URL, or assume that a missing account field means false. A faithful
second implementation makes those errors observable.

Full server parity across five or six projects would be hard to sustain. Promise
specific, versioned client workflows for each backend. Leave federation, delivery,
and the implementation of upstream servers outside the scope of the project.

## What the source shows

Reviewed [GoToSocial at 35f86af](https://codeberg.org/superseriousbusiness/gotosocial/src/commit/35f86afc9e9b0fab4fb17d155905b1f9f6db9d00)
in `../REFERENCE/gotosocial`. Paths below are relative to that revision. This is a
source review. No live interoperability or performance claims follow from it.

| Area | Evidence in GoToSocial | Implication for the mock |
| --- | --- | --- |
| Discovery | `internal/api/client/instance/instance.go` registers both instance versions. `internal/api/model/instancev2.go` includes `account_domain`, `description_text` and `custom_css`. | Give each version its own serializer. Exercise a host whose account domain differs from its server domain. |
| IDs and paging | `internal/id/ulid.go` and `internal/api/client/timelines/home.go` use ULIDs in links. Home defaults to 20 items, with a maximum of 40. | Generate deterministic, sortable ULIDs. Follow returned Link headers forward and back. Test a cursor containing letters and several posts in one millisecond. |
| Accounts | `internal/api/model/account.go` has optional `enable_rss`, `custom_css`, `role`, `roles` and `source`. | Assert key presence separately from value. Capture owner and public views of the same user. |
| Posts | `internal/api/model/status.go` models `local_only`, `content_type` and `interaction_policy`. | Define GoToSocial request parsing and response rendering independently. Never accept a policy and silently discard it. |
| Interactions | `internal/api/client/interactionrequests/interactionrequests.go` exposes list, get, authorize and reject under `/api/v1/interaction_requests`. | Treat pending requests and approval as a separate state machine. Defer until basic posting works. |
| Authorization | `docs/api/authentication.md` starts with application registration. `internal/api/client/timelines/home.go` checks token requirements. | Record accepted grants, scopes, error status and body per route. A seeded bearer token alone cannot establish OAuth parity. |

The existing mock imports routers and database initialization directly in
`mastodon_mock/app.py`. `mastodon_mock/routers/statuses.py` converts reply, quote
and media IDs to integers. That conversion would lose a GoToSocial identifier
before serialization. Changing the advertised version or adapting responses at
the end of a request would miss this class of client bug.

## One distribution, independent implementations

Proposed interface, shown for planning only:

```sh
mastodon_mock serve --in-memory --port 3000
mastodon_mock serve --backend gotosocial --in-memory --port 3001
```

1. Keep the default and current Python imports working. Leave Mastodon's factory
   where it is. Dispatch in the CLI before loading server configuration or
   importing a backend. A small explicit table of supported names and lazy factory
   imports is enough. Reject unknown names before creating files or opening ports.
2. Put GoToSocial under `mastodon_mock/backends/gotosocial/`. It owns configuration,
   API types, ORM base and metadata, migrations, ID generation, auth, handlers,
   serialization, errors, seed records and tests. **No shared data structures.**
   No common Account, Status, DTO, database table, seed schema or intermediate
   normalized representation. Do not subclass Mastodon models.
3. Share only behavior demonstrated to be identical. Initially restrict this to
   packaging, process launch, port selection and test process cleanup. Pass
   primitive launch arguments. Similar-looking handlers stay separate. Before
   extracting even a small utility, require identical edge cases and tests for
   each caller. Enforce the boundary with import tests in both directions.
4. Separate database paths, media directories, tokens and migration histories.
   Recognize backend ownership before running any migrations. Refuse a wrong or
   unknown database without modifying it. Keep existing Mastodon files usable.
   Resetting one process must leave all others intact.
5. Treat `mocked_version` as a Mastodon setting. Reject backend-specific options
   on the wrong server. Do not expose Mastodon-only admin routes, fixtures or
   Mock Console on GoToSocial by default. Keep the bundled Angular client frozen.
6. Maintain a separate contract snapshot, provenance and reviewed drift report
   per backend. Start with `docs/api/swagger.yaml` for GoToSocial, checking it
   against handler code and sanitized responses from a pinned local release.
   Never merge schemas, allowlists or coverage totals. Keep upstream source out
   of the wheel. Implement from observed behavior without copying Go code.

## First milestone and acceptance tests

Begin with one reproducible release and two local users. Run a real GoToSocial
instance in an isolated development environment to establish fixtures. Record
the exact tag, configuration, request, status, headers and body. Redact tokens
and normalize only volatile values, preserving ID shape, ordering and omissions.

| Client scenario | What must pass |
| --- | --- |
| Discover and connect | Fetch both instance versions, register an app, authorize, exchange the code and verify credentials. Compare invalid token and insufficient scope responses. |
| Read and write | Post, fetch, reply, list the home timeline and delete. Use returned IDs unchanged. Confirm the second user sees the correct posts. |
| Page through a busy timeline | Seed more than 40 entries. Follow both links, insert a post between reads and check ordering, duplicates and boundaries against the reference. |
| Encounter a difference | Exercise a local-only post and an omitted optional account field. Demonstrate at least one client assumption that passes on Mastodon and fails on GoToSocial. |
| Isolate state | Run both servers concurrently, reset one and restart the other. Prove wrong-backend database rejection and unchanged Mastodon contracts. |

Run identical *client actions* across the matrix. Backend-specific fixtures and
assertions stay in separate test modules. Distinguish an upstream unsupported
route from an unimplemented mock route in the published coverage table. Only
claim unsupported behavior after observing the upstream response.

**Go/no-go:** proceed beyond the experiment when an unmodified client completes
the round trip, the differences are observable, both suites run offline, and
adding the backend has required no conditional branches in Mastodon domain code.
If the experiment needs federation or a new UI to be useful, stop at the tested
subset. Track drift review time and client bugs caught before adding backend three.

## Candidates after GoToSocial

Evaluate Pleroma and Akkoma independently, then a Mastodon variant such as
Glitch-soc. Use the same entry test for every candidate, including Pixelfed.
An existing Mastodon client must be able to discover the server, authenticate,
read and post through Mastodon-compatible endpoints. Require a named client use
case, a reproducible reference release and a maintainer for contract drift.
ActivityPub support alone does not qualify a server. Exclude unrelated client
protocols such as native Misskey, Lemmy and AT Protocol APIs.
