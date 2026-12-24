"""GoToSocial 0.22.6 client workflows and sanitized testrig observations."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from mastodon_mock.backends.gotosocial import Config, create_app
from mastodon_mock.testing import MockServer

REFERENCE = json.loads(Path(__file__).with_name("gotosocial_reference.json").read_text(encoding="utf-8"))
HOME = "/api/v1/timelines/home"
POSTS = "/api/v1/statuses"
ME = "/api/v1/accounts/verify_credentials"


def auth(username: str) -> dict[str, str]:
    """Build a seeded user header."""
    return {"Authorization": f"Bearer gts_{username}"}


@pytest.fixture()
def client() -> Iterator[TestClient]:
    """A clean instance for each workflow."""
    with TestClient(create_app(), headers=auth("alice")) as browser:
        yield browser


def test_reference_shapes(client: TestClient) -> None:
    """Compare key presence and error bodies with a real, isolated GoToSocial testrig."""
    post = client.post(
        POSTS, data={"status": "**Local**", "local_only": "true", "content_type": "text/markdown"}
    ).json()
    assert sorted(post) == REFERENCE["status_keys"]
    assert post["content"] == REFERENCE["content"]
    assert post["interaction_policy"] == REFERENCE["policy"]
    assert post["local_only"] is True
    assert re.fullmatch("[0-7][0-9A-HJKMNP-TV-Z]{25}", post["id"])
    assert post["url"].endswith("/@alice/statuses/" + post["id"])
    assert "source" not in post["account"]
    assert client.get(ME).json()["source"]["status_content_type"] == "text/plain"
    assert "local_only" not in client.post(POSTS, json={"status": "hello"}).json()
    errors = {
        "invalid": client.get(HOME, headers=auth("invalid")),
        "bad_limit": client.get(HOME + "?limit=bad"),
        "missing": client.get(POSTS + "/123"),
        "empty": client.post(POSTS, data={"status": ""}),
        "visibility": client.post(POSTS, json={"status": "hi", "visibility": "bad"}),
    }
    client.headers.clear()
    errors["anonymous"] = client.get(HOME)
    for key, response in errors.items():
        assert [response.status_code, response.json()["error"]] == REFERENCE["errors"][key]
    assert client.get("/api/v1/timelines/public").status_code == 401


def test_oauth(client: TestClient) -> None:
    """Authorize a scoped user, reject substitution and replay, then revoke."""
    client.headers.clear()
    callback = "https://app.example/callback?mode=test"
    app = client.post(
        "/api/v1/apps", json={"client_name": "reader", "redirect_uris": callback, "scopes": "read write"}
    ).json()
    credentials = {key: app[key] for key in ("client_id", "client_secret")}
    assert "vapid_key" in app and "client_secret_expires_at" not in app
    app_token = client.post("/oauth/token", data={**credentials, "grant_type": "client_credentials"}).json()
    assert app_token["expires_in"] == 7200
    assert client.get(ME, headers={"Authorization": "Bearer " + app_token["access_token"]}).status_code == 401
    verifier = "a" * 48
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    fields = {
        "client_id": app["client_id"],
        "scope": "read:accounts",
        "response_type": "code",
        "redirect_uri": callback,
        "state": "a & b",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    assert "alice" in client.get("/oauth/authorize", params=fields).text
    assert client.get("/oauth/authorize", params={**fields, "scope": "push"}).status_code == 400
    result = client.post("/oauth/authorize", data={**fields, "username": "bob"}, follow_redirects=False)
    query = parse_qs(urlsplit(result.headers["location"]).query)
    assert query["state"] == ["a & b"] and query["mode"] == ["test"]
    grant = {
        **credentials,
        "code": query["code"][0],
        "grant_type": "authorization_code",
        "redirect_uri": callback,
        "code_verifier": verifier,
    }
    for field in ("redirect_uri", "code_verifier", "client_secret"):
        assert client.post("/oauth/token", data={**grant, field: "wrong"}).status_code >= 400
    token = client.post("/oauth/token", data=grant).json()["access_token"]
    assert client.post("/oauth/token", data=grant).status_code == 400
    client.headers.update({"Authorization": "Bearer " + token})
    assert client.get(ME).json()["username"] == "bob"
    denied = client.get(HOME)
    assert [denied.status_code, denied.json()["error"]] == REFERENCE["errors"]["insufficient"]
    assert client.post(POSTS, json={"status": "forbidden"}).status_code == 403
    assert client.post("/oauth/revoke", data={**credentials, "token": token}).is_success
    assert client.get(ME).status_code == 401


def test_thread_and_visibility(client: TestClient) -> None:
    """Private and direct messages, context, favourites and ownership use distinct viewers."""
    post = client.post(POSTS, json={"status": "followers only", "visibility": "private"}).json()
    path = POSTS + "/" + post["id"]
    assert client.get(path, headers=auth("carol")).status_code == 404
    assert client.get("/api/v1/timelines/public").json() == []
    assert client.get(HOME, headers=auth("bob")).json()[0]["id"] == post["id"]
    reply = client.post(
        POSTS, headers=auth("bob"), json={"status": "hello", "in_reply_to_id": post["id"], "visibility": "direct"}
    ).json()
    assert reply["in_reply_to_account_id"] == post["account"]["id"]
    assert client.get(path + "/context").json()["descendants"][0]["id"] == reply["id"]
    assert client.get(POSTS + "/" + reply["id"], headers=auth("carol")).status_code == 404
    for _ in range(2):
        assert client.post(path + "/favourite", headers=auth("bob")).json()["favourites_count"] == 1
    assert client.get(path).json()["favourited"] is False
    assert client.delete(path, headers=auth("bob")).status_code == 404
    assert client.delete(path).json()["text"] == "followers only"
    assert client.get(path).status_code == 404
    assert client.post(POSTS, json={"status": "x" * 5001}).status_code == 400
    assert client.post(POSTS, json={"status": "x" * 5000}).is_success
    assert client.post(POSTS, json={"status": "x", "interaction_policy": {}}).status_code == 422


def test_pagination_and_restart(tmp_path: Path) -> None:
    """Exercise same-millisecond ordering and follow actual links around a concurrent insert."""
    config = Config(database=str(tmp_path / "test.sqlite"), demo=True)
    with TestClient(create_app(config), headers=auth("alice")) as browser:
        first = browser.get(HOME + "?limit=20")
        ids = [post["id"] for post in first.json()]
        assert len(ids) == 20
        assert len(browser.get(HOME + "?limit=99").json()) == 40
        new = browser.post(POSTS, json={"status": "new"}).json()
        second = browser.get(first.links["next"]["url"])
        assert browser.get(second.links["prev"]["url"]).json()[0]["id"] == ids[0]
        ids.extend(post["id"] for post in second.json())
        last = browser.get(second.links["next"]["url"])
        ids.extend(post["id"] for post in last.json())
        assert len(ids) == 48 and ids == sorted(set(ids), reverse=True)
        assert browser.get(last.links["next"]["url"]).json() == []
        assert browser.get(HOME + "?since_id=" + ids[0]).json() == [new]
    with TestClient(create_app(config), headers=auth("alice")) as browser:
        assert browser.get(HOME).json()[0]["id"] == new["id"]
        assert browser.post("/api/v1/_mock/reset").is_success
        assert browser.get(HOME).json()[0]["id"] == ids[0]


def test_client_matrix() -> None:
    """Drive the same real HTTP client against two concurrently running implementations."""
    with MockServer() as mastodon, MockServer(backend="gotosocial") as gts:
        posted: list[Any] = []
        for server in (mastodon, gts):
            alice = server.client("alice")
            bob = server.client("bob")
            alice_id = alice.account_verify_credentials().id
            bob.account_follow(alice_id)
            post = alice.status_post("Hello from a real client")
            assert post.id in [status.id for status in bob.timeline_home()]
            posted.append(post)
        assert str(posted[0].id).isdigit()
        assert not str(posted[1].id).isdigit()
        assert posted[1].url.startswith(gts.base_url)
        gts.reset()
        assert not gts.client().timeline_home()
        assert mastodon.client().status(posted[0].id).content == posted[0].content


def test_inboxes_and_saved_posts(client: TestClient) -> None:
    """Preserve notification ownership, unique actions and action-based cursors."""
    inbox = "/api/v1/notifications"
    posts = [client.post(POSTS, json={"status": f"post {i}"}).json() for i in range(2)]
    for post in reversed(posts):
        path = POSTS + "/" + post["id"]
        for action in ("favourite", "bookmark", "favourite"):
            assert client.post(path + "/" + action, headers=auth("bob")).is_success
    events = client.get(inbox, params={"types[]": "favourite"}).json()
    assert len(events) == 2
    assert events[0]["account"]["username"] == "bob"
    assert events[0]["status"]["id"] == posts[0]["id"]
    assert client.get(inbox + "/" + events[0]["id"], headers=auth("bob")).status_code == 404
    assert client.get(inbox, params={"exclude_types[]": "favourite"}).json() == []
    assert client.get("/api/v2/notifications").status_code == 404
    for collection in ("favourites", "bookmarks"):
        page = client.get("/api/v1/" + collection + "?limit=1", headers=auth("bob"))
        assert page.json()[0]["id"] == posts[0]["id"]
        assert posts[0]["id"] not in page.links["next"]["url"]
        assert client.get(page.links["next"]["url"], headers=auth("bob")).json()[0]["id"] == posts[1]["id"]
    assert client.post(inbox + "/clear").is_success
    assert client.get(inbox).json() == []
    client.post(POSTS, json={"status": "@bob hi", "visibility": "direct"})
    assert client.get(inbox, headers=auth("bob")).json()[0]["type"] == "mention"
    assert client.get("/api/v2/search?q=hi", headers=auth("carol")).json()["statuses"] == []


def test_account_domain_and_follows() -> None:
    """Lookup uses the independent domain and follow actions affect home visibility."""
    with TestClient(create_app(Config(account_domain="test.example")), headers=auth("carol")) as browser:
        actor = browser.get("/api/v1/accounts/lookup?acct=alice@test.example").json()
        path = "/api/v1/accounts/" + actor["id"]
        assert browser.get(path).json() == actor
        assert browser.post(path + "/follow").json()["following"]
        post = browser.post(POSTS, headers=auth("alice"), json={"status": "news", "visibility": "private"}).json()
        assert browser.get(HOME).json()[0]["id"] == post["id"]
        assert browser.post(path + "/unfollow").json()["following"] is False
        assert browser.get(path + "/statuses").json() == []
        assert browser.get(HOME).json() == []
