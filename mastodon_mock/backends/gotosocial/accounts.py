"""Accounts and directed follow relationships for the GoToSocial fixtures."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Request

from .discovery import account
from .protocol import authenticate, fail
from .storage import Database, notify

__all__ = ["follows", "require_account", "router"]

router = APIRouter(prefix="/api/v1/accounts")


def require_account(db: sqlite3.Connection, uid: str) -> None:
    """Reject unknown accounts without converting IDs to integers."""
    if not db.execute("SELECT 1 FROM accounts WHERE id=?", (uid,)).fetchone():
        fail(404)


def follows(db: sqlite3.Connection, actor: str, target: str) -> bool:
    """Check one direction of a follow relationship."""
    return db.execute("SELECT 1 FROM follows WHERE actor=? AND target=?", (actor, target)).fetchone() is not None


def relationship(db: sqlite3.Connection, actor: str, target: str) -> dict[str, Any]:
    """Build the relationship as observed by the requesting user."""
    following = follows(db, actor, target)
    return {
        "id": target,
        "following": following,
        "followed_by": follows(db, actor=target, target=actor),
        "showing_reblogs": following,
        "notifying": False,
        "blocking": False,
        "blocked_by": False,
        "muting": False,
        "muting_notifications": False,
        "requested": False,
        "requested_by": False,
        "domain_blocking": False,
        "endorsed": False,
        "note": "",
    }


@router.get("/verify_credentials")
async def credentials(request: Request, db: Database) -> dict[str, Any]:
    """Return settings for the current account."""
    uid = authenticate(request, db, "profile", "read:accounts")["account"]
    return account(db, request.app.state.config, uid, owner=True)


@router.get("/lookup")
async def lookup(request: Request, db: Database, acct: str = "") -> dict[str, Any]:
    """Resolve local handles using the account domain or host."""
    authenticate(request, db, "read:accounts")
    config = request.app.state.config
    name, _, domain = acct.lstrip("@").partition("@")
    if domain and domain not in (config.account_domain, config.origin.split("://")[1]):
        fail(404)
    row = db.execute("SELECT id FROM accounts WHERE username=?", (name.lower(),)).fetchone()
    if not row:
        fail(404)
    return account(db, config, row[0])


@router.get("/relationships")
async def relationships(request: Request, db: Database) -> list[dict[str, Any]]:
    """Resolve repeated IDs using Mastodon-style query keys."""
    actor = authenticate(request, db, "read:accounts")["account"]
    ids = request.query_params.getlist("id[]") or request.query_params.getlist("id")
    return [
        relationship(db, actor, uid)
        for uid in ids
        if db.execute("SELECT 1 FROM accounts WHERE id=?", (uid,)).fetchone()
    ]


@router.get("/{uid}")
async def get_account(request: Request, db: Database, uid: str) -> dict[str, Any]:
    """Show the public view, even for the caller's own ID."""
    authenticate(request, db, "read:accounts")
    require_account(db, uid)
    return account(db, request.app.state.config, uid)


@router.post("/{uid}/follow")
@router.post("/{uid}/unfollow")
async def change_follow(request: Request, db: Database, uid: str) -> dict[str, Any]:
    """Update one edge and return the new relationship."""
    actor = authenticate(request, db, "write:follows", "follow")["account"]
    require_account(db, uid)
    if uid == actor:
        fail(406, "cannot follow yourself")
    if request.url.path.endswith("/follow"):
        if db.execute("INSERT OR IGNORE INTO follows VALUES (?,?)", (actor, uid)).rowcount:
            notify(db, uid, actor, "follow")
    else:
        db.execute("DELETE FROM follows WHERE actor=? AND target=?", (actor, uid))
    return relationship(db, actor, uid)
