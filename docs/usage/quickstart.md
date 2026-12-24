# Quick Start

## Run the server

```bash
mastodon_mock serve --in-memory
```

By default it binds `127.0.0.1:3000` with an in-memory SQLite database seeded with a single
`testuser` account (token `mock_token`). Useful commands and flags:

- `serve --config PATH` - load a `.mastodon_mock.toml` config file.
- `serve --host HOST --port PORT` - override the bind address.
- `serve --in-memory` - force an ephemeral in-memory database.
- `gen-data --preset small --database PATH` - bulk-generate sample accounts, follows,
  statuses, and engagement into a SQLite file.
- `db upgrade` - run Alembic migrations against a file-backed database.

Run `mastodon_mock --help` for the full reference.

Open [the product page](http://127.0.0.1:3000/) or go straight to
[Mock Console](admin-ui.md) at `/_ui/` to create users, browse timelines and review reports.

## Try GoToSocial alongside Mastodon

In a second terminal, start the experimental backend with 48 demo posts.

```bash
mastodon_mock serve --backend gotosocial --demo
```

Connect to `http://127.0.0.1:3001` with the token `gts_alice`. Follow the
[GoToSocial guide](gotosocial.md) to test pagination, OAuth and account visibility.
The examples and TOML settings below use the default Mastodon backend.

## Talk to it with Mastodon.py

```python
from mastodon import Mastodon

client = Mastodon(access_token="mock_token", api_base_url="http://127.0.0.1:3000")
status = client.status_post("hello from a mock!")
print(client.status(status.id).content)
```

## Use it in tests

The mock is designed to be started from a pytest fixture with your own seeded accounts, so
each test gets a fast, deterministic, multi-account Mastodon to drive. That's the main use
case. See **[Writing Tests Against the Mock](writing-tests.md)** for ready-made fixtures
and examples.

```python
from mastodon import Mastodon

alice = Mastodon(access_token="alice_token", api_base_url=live_server)
bob = Mastodon(access_token="bob_token", api_base_url=live_server)

alice.account_follow(bob.account_verify_credentials().id)
bob.status_post("hi alice")
assert any("hi alice" in s.content for s in alice.timeline_home())
```

## Configuration

Configuration is resolved in order: an explicit `--config` path (or `./.mastodon_mock.toml`),
then `[tool.mastodon_mock]` in `./pyproject.toml`, then built-in defaults. A minimal seed:

```toml
[[seed.accounts]]
username = "alice"
display_name = "Alice"
access_token = "alice_token"

[[seed.accounts]]
username = "bob"
access_token = "bob_token"

[[seed.follows]]
follower = "alice"
following = "bob"

[database]
path = ":memory:"
```

For a durable database, set `[database].path` to a SQLite filename. To apply the
packaged Alembic migrations, run `mastodon_mock db upgrade --config PATH` using
that config. Relative database paths resolve from the working directory, just
as they do for `serve`. The command does not require a source checkout and
rejects `:memory:` because an ephemeral migration cannot upgrade a durable file.
Files initialized by `serve` or `gen-data` without an Alembic revision are adopted
only if their schema matches the current version. An older or unknown unversioned
schema is left unchanged and requires a reviewed migration baseline before upgrading.

The CLI infers `http` or `https` for generated asset and API URLs from its TLS
settings. When a reverse proxy terminates HTTPS, set top-level `domain` and
`url_scheme = "https"` in the config to advertise the public origin. Direct
Python `create_app()` construction retains HTTPS URLs unless `url_scheme` is set.

Sample-data defaults live under `[sample_data]`. They are used by `mastodon_mock gen-data`
and by the UI's sample-data button, but unlike seed data they append a throwaway cohort
rather than defining exact startup state.

## Next steps

- [HTTPS and Real Mastodon Clients](https-and-real-clients.md) - connect Whalebird,
  Fedistar, or another real Mastodon client (not just Mastodon.py) to the mock.
- [How It Works](../overview/how-it-works.md) - the model, the request lifecycle, and auth.
- [Writing Tests Against the Mock](writing-tests.md) - fixtures, examples, the dual-suite
  pattern.
- [Data Generation](data-generation.md) - exact seed data versus bulk-generated sample data.
- [Admin UI and API](admin-ui.md) - bundled UI and moderation endpoint support.
- [What Is and Isn't Mocked](../reference/coverage.md) - coverage levels per API area.
