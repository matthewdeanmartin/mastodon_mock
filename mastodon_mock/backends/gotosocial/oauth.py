"""Local consent and OAuth grants for GoToSocial client tests."""

from __future__ import annotations

import base64
import hashlib
import secrets
import sqlite3
import time
from html import escape
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from .protocol import Body, authenticate, fail, permits
from .storage import Database, new_id, timestamp

__all__ = ["router"]

router = APIRouter()
OOB = "urn:ietf:wg:oauth:2.0:oob"


def application(row: sqlite3.Row) -> dict[str, Any]:
    """Return app fields without disclosing client credentials."""
    return {
        "id": row["id"],
        "name": row["name"],
        "redirect_uri": row["redirects"],
        "redirect_uris": row["redirects"].splitlines(),
        "scopes": row["scopes"].split(),
    }


def find_app(db: sqlite3.Connection, client: str) -> sqlite3.Row:
    """Resolve a local application registration."""
    row: sqlite3.Row | None = db.execute("SELECT * FROM apps WHERE client=?", (client,)).fetchone()
    if row is None:
        fail(401, "invalid client")
    return row


def validate_scopes(available: str, requested: str) -> str:
    """Keep grants within the registered scopes."""
    if not requested.split() or not all(permits(available, scope) for scope in requested.split()):
        fail(400, "invalid scope")
    return requested


@router.post("/api/v1/apps")
async def register(body: Body, db: Database) -> dict[str, Any]:
    """Register one client with newline-delimited redirect URIs."""
    name = body.get("client_name")
    redirects = body.get("redirect_uris") or OOB
    scopes = body.get("scopes") or "read"
    if not all(isinstance(item, str) and item.strip() for item in (name, redirects, scopes)):
        fail(400, "invalid application fields")
    for uri in redirects.splitlines():
        try:
            target = urlsplit(uri)
        except ValueError:
            fail(400, "invalid redirect_uri")
        if not target.scheme or target.scheme.lower() in {"data", "javascript", "file", "vbscript"} or target.fragment:
            fail(400, "invalid redirect_uri")
    client = secrets.token_urlsafe(24)
    secret = secrets.token_urlsafe(32)
    db.execute("INSERT INTO apps VALUES (?,?,?,?,?,?)", (new_id(db), name, client, secret, redirects, scopes))
    return {
        **application(find_app(db, client)),
        "client_id": client,
        "client_secret": secret,
        "vapid_key": "VAPID_PUBLIC_KEY_PLACEHOLDER",
        "created_at": timestamp(time.time_ns() // 1_000_000),
    }


@router.get("/api/v1/apps/verify_credentials")
async def verify(request: Request, db: Database) -> dict[str, Any]:
    """GoToSocial treats verify_credentials as an unknown managed application ID."""
    authenticate(request, db, "read:applications")
    fail(404)


def authorization(db: sqlite3.Connection, fields: dict[str, Any]) -> tuple[str, str, str]:
    """Bind a consent request to an exact registered callback and scope."""
    client = str(fields.get("client_id", ""))
    app = find_app(db, client)
    redirect = str(fields.get("redirect_uri", ""))
    if fields.get("response_type") != "code" or redirect not in app["redirects"].splitlines():
        fail(400, "invalid authorization request")
    if "code_challenge" in fields and (fields.get("code_challenge_method") != "S256" or not fields["code_challenge"]):
        fail(400, "expected S256 challenge")
    return client, redirect, validate_scopes(app["scopes"], str(fields.get("scope") or "read"))


@router.get("/oauth/authorize")
async def consent(request: Request, db: Database) -> HTMLResponse:
    """Present only synthetic users. No real passwords are accepted."""
    fields = dict(request.query_params)
    _, _, scopes = authorization(db, fields)
    hidden = "".join(f'<input type="hidden" name="{escape(k)}" value="{escape(v)}">' for k, v in fields.items())
    options = "".join(f"<option>{row[0]}</option>" for row in db.execute("SELECT username FROM accounts"))
    return HTMLResponse(
        f'<h1>GoToSocial Mock</h1><form method="post" action="/oauth/authorize">{hidden}'
        f'<select name="username">{options}</select><button>Allow {escape(scopes)}</button></form>'
    )


@router.post("/oauth/authorize")
async def authorize(body: Body, db: Database) -> Response:
    """Issue a single-use code with a five-minute lifetime."""
    client, redirect, scopes = authorization(db, body)
    user = db.execute("SELECT id FROM accounts WHERE username=?", (str(body.get("username", "")),)).fetchone()
    if not user:
        fail(400, "choose a local account")
    code = secrets.token_urlsafe(24)
    db.execute(
        "INSERT INTO codes VALUES (?,?,?,?,?,?,?)",
        (code, client, user[0], redirect, scopes, int(time.time()) + 300, str(body.get("code_challenge", ""))),
    )
    if redirect == OOB:
        return HTMLResponse(f"<code>{code}</code>")
    uri = urlsplit(redirect)
    query = urlencode({"code": code, "state": body["state"]} if "state" in body else {"code": code})
    return RedirectResponse(urlunsplit(uri._replace(query="&".join(filter(None, [uri.query, query])))), status_code=302)


def credentials(db: sqlite3.Connection, body: dict[str, Any]) -> sqlite3.Row:
    """Validate a local client secret."""
    app = find_app(db, str(body.get("client_id", "")))
    if app["secret"] != body.get("client_secret"):
        fail(401, "invalid client")
    return app


@router.post("/oauth/token")
async def token(body: Body, db: Database) -> dict[str, Any]:
    """Exchange a code or request an app-only token."""
    app = credentials(db, body)
    now = int(time.time())
    uid = None
    if body.get("grant_type") == "authorization_code":
        grant = db.execute(
            "SELECT * FROM codes WHERE code=? AND client=? AND redirect=? AND expires>?",
            (str(body.get("code", "")), app["client"], str(body.get("redirect_uri", "")), now),
        ).fetchone()
        if not grant:
            fail(400, "invalid grant")
        if grant["challenge"]:
            verifier = str(body.get("code_verifier") or "")
            digest = hashlib.sha256(verifier.encode()).digest()
            if not verifier or base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != grant["challenge"]:
                fail(400, "invalid grant")
        db.execute("DELETE FROM codes WHERE code=?", (grant["code"],))
        uid = grant["account"]
        scopes = grant["scopes"]
    elif body.get("grant_type") == "client_credentials":
        scopes = validate_scopes(app["scopes"], str(body.get("scope") or "read"))
    else:
        fail(400, "unsupported grant type")
    value = secrets.token_urlsafe(32)
    db.execute("INSERT INTO tokens VALUES (?,?,?,?,?)", (value, app["client"], uid, scopes, now))
    return {
        **({"expires_in": 7200} if uid is None else {}),
        "access_token": value,
        "token_type": "Bearer",  # nosec B105 - token scheme
        "scope": scopes,
        "created_at": now,
    }


@router.post("/oauth/revoke")
async def revoke(body: Body, db: Database) -> dict[str, Any]:
    """Revoke only tokens issued to this application."""
    app = credentials(db, body)
    db.execute("DELETE FROM tokens WHERE client=? AND token=?", (app["client"], str(body.get("token", ""))))
    return {}
