"""Client-facing GoToSocial compatibility tests."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mastodon_mock.backends.gotosocial import Config, create_app


def test_discovery() -> None:
    """Clients can identify GoToSocial without parsing a Mastodon version."""
    with TestClient(create_app(Config(account_domain="example.org"))) as client:
        node = client.get("/.well-known/nodeinfo").json()["links"][-1]
        assert client.get(node["href"]).json()["software"]["name"] == "gotosocial"
        v1 = client.get("/api/v1/instance").json()
        v2 = client.get("/api/v2/instance").json()
        assert v1["uri"] == v2["domain"] == "localhost:3001"
        assert v2["account_domain"] == "example.org"
        assert v1["max_toot_chars"] == v2["configuration"]["statuses"]["max_characters"] == 5000
        assert "api_versions" not in v2
        assert client.get("/_ui/").status_code == 404
        assert client.get("/api/v1/admin/accounts").status_code == 404


def test_storage_isolation(tmp_path: Path) -> None:
    """Opening the wrong database must leave it byte-for-byte intact."""
    from mastodon_mock.app import create_app as mastodon
    from mastodon_mock.config import MastodonMockConfig

    path = tmp_path / "state.db"
    config = MastodonMockConfig()
    config.database.path = str(path)
    with TestClient(mastodon(config)):
        pass
    original = path.read_bytes()
    with pytest.raises(ValueError, match="GoToSocial"), TestClient(create_app(Config(database=str(path)))):
        pass
    assert path.read_bytes() == original
    other = tmp_path / "gts.db"
    with TestClient(create_app(Config(database=str(other)))):
        pass
    original = other.read_bytes()
    config.database.path = str(other)
    with pytest.raises(ValueError, match="GoToSocial"), TestClient(mastodon(config)):
        pass
    assert other.read_bytes() == original


def test_cli_uses_independent_configuration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A Mastodon TOML file must have no effect on the GoToSocial listener."""
    from mastodon_mock import cli

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".mastodon_mock.toml").write_text("invalid TOML!", encoding="utf-8")
    captured = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kwargs: captured.append((app, kwargs)))
    cli.main(["serve", "--backend", "gotosocial", "--port", "3017", "--account-domain", "people.test", "--demo"])
    app, options = captured[0]
    assert options["port"] == 3017
    with TestClient(app, headers={"Authorization": "Bearer gts_alice"}) as browser:
        info = browser.get("/api/v2/instance").json()
        assert info["domain"] == "localhost:3017"
        assert info["account_domain"] == "people.test"
        assert browser.get("/api/v1/timelines/home").json()
    with pytest.raises(SystemExit):
        cli.main(["serve", "--backend", "gotosocial", "--config", "mastodon.toml"])
    with pytest.raises(SystemExit):
        cli.main(["serve", "--backend", "unknown"])


def test_gotosocial_module_boundary() -> None:
    """Keep Mastodon domain modules out of the GoToSocial implementation and vice versa."""
    import ast

    root = Path(__file__).resolve().parents[1] / "mastodon_mock"
    backend = root / "backends" / "gotosocial"
    for folder in (backend, root / "db", root / "routers", root / "serializers"):
        for module in folder.rglob("*.py"):
            tree = ast.parse(module.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    assert node.level <= 1, module
                    names = [node.module or ""]
                elif isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                else:
                    continue
                for name in names:
                    if folder == backend:
                        assert name != "mastodon_mock" and not name.startswith("mastodon_mock."), module
                    else:
                        assert not name.startswith("mastodon_mock.backends"), module
