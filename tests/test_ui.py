"""Smoke tests for the product page and bundled Mock Console."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mastodon_mock.app import create_app
from mastodon_mock.ui import ui_dist_dir

UI_BUILT = (ui_dist_dir() / "index.html").is_file()


@pytest.fixture()
def client() -> Iterator[TestClient]:
    """A TestClient over a default in-memory app."""
    with TestClient(create_app()) as test_client:
        yield test_client


@pytest.mark.parametrize("built", [True, False])
def test_homepage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, built: bool) -> None:
    """Serve HTML with working assets and only advertise an available console."""
    monkeypatch.setattr("mastodon_mock.ui._UI_DIR", tmp_path)
    if built:
        (tmp_path / "index.html").write_text("Console", encoding="utf-8")
    with TestClient(create_app()) as browser:
        page = browser.get("/", follow_redirects=False)
        assert page.status_code == 200
        assert "text/html" in page.headers["content-type"]
        assert "Mock Console" in page.text
        assert ('href="/_ui/"' in page.text) == built
        assert ('href="#build"' in page.text) != built
        assert browser.get("/about").text == page.text
        assert browser.get("/_product/style.css").is_success
        assert browser.get("/_product/reports.png").is_success


@pytest.mark.skipif(not UI_BUILT, reason="UI not built (run `make ui`)")
def test_ui_index_served(client: TestClient) -> None:
    """``/_ui/`` serves the SPA shell."""
    resp = client.get("/_ui/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "<app-root" in resp.text


@pytest.mark.skipif(not UI_BUILT, reason="UI not built (run `make ui`)")
def test_ui_bare_path_redirects(client: TestClient) -> None:
    """``/_ui`` (no trailing slash) redirects to ``/_ui/``."""
    resp = client.get("/_ui", follow_redirects=False)
    assert resp.status_code in (307, 308)
    assert resp.headers["location"] == "/_ui/"


@pytest.mark.skipif(not UI_BUILT, reason="UI not built (run `make ui`)")
def test_ui_deep_link_falls_back_to_index(client: TestClient) -> None:
    """An unknown client-side route under /_ui/ falls back to index.html (SPA routing)."""
    resp = client.get("/_ui/statuses/123", follow_redirects=False)
    assert resp.status_code == 200
    assert "<app-root" in resp.text


@pytest.mark.skipif(not UI_BUILT, reason="UI not built (run `make ui`)")
def test_ui_does_not_shadow_api(client: TestClient) -> None:
    """The UI mount must not intercept API routes."""
    body = client.get("/api/v1/instance").json()
    assert "version" in body
