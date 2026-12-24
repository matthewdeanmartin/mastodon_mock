"""Consumer workflows introduced in the Mastodon 5.0 production API."""

from __future__ import annotations

import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from mastodon_mock.app import create_app
from mastodon_mock.config import MastodonMockConfig
from mastodon_mock.db.models import Account, Status, StatusMention


@pytest.mark.parametrize("approval", [False, True])
def test_signup_through_oauth(approval: bool) -> None:
    """Create an account, exchange the one-use code, and discover its approval state."""
    with TestClient(create_app(MastodonMockConfig(registration_approval_required=approval))) as client:
        callback = "https://client.example/callback"
        app = client.post("/api/v1/apps", json={"client_name": "client", "redirect_uris": callback}).json()
        assert "vapid_key" not in app
        assert app["client_secret_expires_at"] == 0
        assert client.get("/api/v2/instance").json()["configuration"]["vapid"]["public_key"]
        metadata = client.get("/.well-known/oauth-authorization-server").json()
        assert "create" in metadata["prompt_values_supported"]
        query = {
            "client_id": app["client_id"],
            "redirect_uri": callback,
            "response_type": "code",
            "prompt": "create",
            "state": "test & round trip",
        }
        assert (
            client.get("/oauth/authorize", params={**query, "redirect_uri": "https://other.example"}).status_code == 400
        )
        assert 'name="username"' in client.get("/oauth/authorize", params=query).text
        verifier = "v" * 43
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        query.update(code_challenge_method="S256", code_challenge=challenge)
        form = {**query, "username": "new_user", "email": "new@example.org"}
        redirect = client.post("/oauth/authorize", data=form, follow_redirects=False)
        assert redirect.status_code == 302
        assert client.post("/oauth/authorize", data=form).status_code == 422
        args = parse_qs(urlsplit(redirect.headers["location"]).query)
        assert args["state"] == [query["state"]]
        grant = {
            "grant_type": "authorization_code",
            "client_id": app["client_id"],
            "client_secret": app["client_secret"],
            "redirect_uri": callback,
            "code": args["code"][0],
        }
        assert client.post("/oauth/token", data={**grant, "redirect_uri": callback + "/other"}).status_code == 400
        assert client.post("/oauth/token", data=grant).status_code == 400
        grant["code_verifier"] = verifier
        if approval:
            grant.pop("client_id")
            grant.pop("client_secret")
            result = client.post("/oauth/token", data=grant, auth=(app["client_id"], app["client_secret"]))
        else:
            result = client.post("/oauth/token", data=grant)
        auth = {"Authorization": "Bearer " + result.json()["access_token"]}
        assert client.post("/oauth/token", data=grant).status_code == 400
        account = client.get(
            "/api/v1/accounts/verify_credentials", params={"allow_nonfunctional": True}, headers=auth
        ).json()
        assert account["username"] == "new_user"
        assert account["state"]["functional"] == (not approval)
        assert account["state"]["error_code"] == ("pending_approval" if approval else None)
        assert client.get("/api/v1/accounts/verify_credentials", headers=auth).status_code == (403 if approval else 200)
        assert client.get("/api/v1/apps/verify_credentials", headers=auth).json()["id"] == app["id"]


def test_filtered_home_honors_visibility_and_pagination() -> None:
    """Each option filters before the page limit and never reveals someone else's DM."""
    with TestClient(create_app(), headers={"Authorization": "Bearer mock_token"}) as client:
        with client.app.state.session_factory() as db:
            viewer = db.scalars(select(Account)).one()
            other = Account(username="other")
            db.add(other)
            db.flush()
            original = Status(account_id=viewer.id, content="original", visibility="public")
            db.add(original)
            db.flush()
            ids = {}
            for name, fields in (
                ("direct", {"visibility": "direct", "account_id": other.id}),
                ("replies", {"in_reply_to_id": original.id}),
                ("quotes", {"quoted_status_id": original.id}),
                ("reblogs", {"reblog_of_id": original.id, "account_id": other.id}),
            ):
                row = Status(**({"account_id": viewer.id, "content": name, "visibility": "public"} | fields))
                db.add(row)
                db.flush()
                ids[name] = str(row.id)
                if name == "direct":
                    db.add(StatusMention(status_id=row.id, account_id=viewer.id))
            secret = Status(account_id=other.id, content="secret", visibility="direct")
            db.add(Status(account_id=viewer.id, content="own boost", reblog_of_id=original.id, visibility="public"))
            db.add(secret)
            db.commit()
            hidden_id, original_id, other_id = str(secret.id), str(original.id), str(other.id)
        client.post(f"/api/v1/accounts/{other_id}/follow")
        path = "/api/v1/timelines/home"
        assert {s["id"] for s in client.get(path).json()} == {original_id, *ids.values()}
        for name, excluded_id in ids.items():
            rows = client.get(path, params={"exclude_" + name: True}).json()
            assert {s["id"] for s in rows} == {original_id, *ids.values()} - {excluded_id, hidden_id}
        rows = client.get(path, params={"limit": 1, **{"exclude_" + k: True for k in ids}}).json()
        assert [s["id"] for s in rows] == [original_id]
        client.put(
            "/api/v1/_mock/settings", json={"appearance": {"display_own_posts": False, "display_own_boosts": True}}
        )
        prefs = client.get("/api/v1/preferences").json()
        assert prefs["displaying:own:boosts"] and not prefs["displaying:own:posts"]
        rows = client.get(path).json()
        assert original_id not in {s["id"] for s in rows}
        assert any(s["account"]["id"] != other_id and s["reblog"] for s in rows)


def test_suspended_collection_owner() -> None:
    """The owner listing disappears and the stored collection cannot be opened."""
    with TestClient(create_app(), headers={"Authorization": "Bearer mock_token"}) as client:
        owner = client.get("/api/v1/accounts/verify_credentials").json()["id"]
        collection = client.post("/api/v1/collections", json={"name": "Directory", "discoverable": True}).json()
        path = f"/api/v1/collections/{collection['collection']['id']}"
        with client.app.state.session_factory() as db:
            account = db.get(Account, int(owner))
            assert account is not None
            account.suspended = True
            db.commit()
        assert client.get(path, headers={"Authorization": ""}).status_code == 403
        assert client.get(f"/api/v1/accounts/{owner}/collections", headers={"Authorization": ""}).status_code == 404


def test_json_profile_fields_and_limits() -> None:
    """An indexed JSON profile update and a form update use the same validation."""
    with TestClient(create_app(), headers={"Authorization": "Bearer mock_token"}) as client:
        path = "/api/v1/profile"
        data = {
            "fields_attributes": {"0": {"name": "Site", "value": "example.org"}},
            "source": {"language": "fr"},
            "indexable": True,
            "hide_collections": True,
        }
        updated = client.patch(path, json=data).json()
        assert updated["fields"][0]["value"] == "example.org"
        assert updated["source"]["language"] == "fr"
        assert updated["indexable"] and updated["hide_collections"]
        assert client.patch(path, data={"fields_attributes[0][value]": "v" * 256}).status_code == 422
        assert client.get(path).json()["fields"] == updated["fields"]


def test_disabled_registration_and_announcement_reactions() -> None:
    """A closed server rejects signup and disabled reactions before mutating state."""
    config = MastodonMockConfig(registrations_enabled=False, disable_announcement_reactions=True)
    with TestClient(create_app(config), headers={"Authorization": "Bearer mock_token"}) as client:
        args = {
            "client_id": "unused",
            "redirect_uri": "urn:ietf:wg:oauth:2.0:oob",
            "response_type": "code",
            "prompt": "create",
        }
        assert client.get("/oauth/authorize", params=args).status_code == 403
        assert client.post("/oauth/authorize", data=args).status_code == 403
        url = "/api/v1/announcements/1/reactions/wave"
        assert client.put(url).status_code == 400
        assert client.delete(url).status_code == 400


def test_preview_response_fields() -> None:
    """Exercise the December 5.0 response requirements with populated rules and push data."""
    config = MastodonMockConfig(rules=["Be kind"])
    with TestClient(create_app(config), headers={"Authorization": "Bearer mock_token"}) as client:
        instance = client.get("/api/v2/instance").json()
        assert instance["configuration"]["media_attachments"]["description_limit"] == 10_000
        assert instance["configuration"]["urls"]["about"].endswith("/about")
        assert instance["rules"] == client.get("/api/v1/instance/rules").json()
        assert instance["rules"][0]["translations"] == {}
        assert client.get("/api/v1/accounts/verify_credentials").json()["source"]["attribution_domains"] == []
        subscription = client.post("/api/v1/push/subscription", data={"subscription[endpoint]": "https://example.org"})
        assert subscription.json()["standard"] is False
