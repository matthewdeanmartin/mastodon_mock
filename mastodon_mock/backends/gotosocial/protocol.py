"""Client request parsing, error envelopes and token scope checks."""

from __future__ import annotations

import sqlite3
import time
from http import HTTPStatus
from typing import Annotated, Any, Never

from fastapi import Depends, HTTPException, Request

__all__ = ["Body", "authenticate", "fail", "permits"]


def fail(status: int, message: str = "") -> Never:
    """Raise a client API error with the GoToSocial status prefix."""
    reason = "Unprocessable Entity" if status == 422 else HTTPStatus(status).phrase
    raise HTTPException(status, f"{reason}: {message}" if message else reason)


async def read_body(request: Request) -> dict[str, Any]:
    """Accept JSON or form fields, as used by OAuth and Mastodon clients."""
    if request.headers.get("content-type", "").split(";")[0].strip() == "application/json":
        try:
            data = await request.json()
        except ValueError:
            fail(400, "invalid JSON")
        if not isinstance(data, dict):
            fail(400, "expected an object")
        return data
    return dict(await request.form())


Body = Annotated[dict[str, Any], Depends(read_body)]


def permits(scopes: str, required: str) -> bool:
    """A broad grant also permits its more specific scopes."""
    return any(required == scope or required.startswith(scope + ":") for scope in scopes.split())


def authenticate(request: Request, db: sqlite3.Connection, *required: str) -> sqlite3.Row:
    """Require a bearer token and one of the specified scopes."""
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    token: sqlite3.Row | None = db.execute("SELECT * FROM tokens WHERE token=?", (value,)).fetchone()
    if (
        scheme.lower() != "bearer"
        or token is None
        or (token["client"] and not token["account"] and token["created"] + 7200 <= time.time())
    ):
        fail(401, "token not supplied")
    if required and not token["account"]:
        fail(401, "user not supplied or not authorized")
    if required and not any(permits(token["scopes"], scope) for scope in required):
        fail(403, "token has insufficient scope permission")
    return token
