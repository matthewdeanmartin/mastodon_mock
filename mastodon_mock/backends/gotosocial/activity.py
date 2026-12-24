"""Per-user notification inboxes, saved posts and local search."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Request, Response

from .discovery import account
from .paging import paginate
from .protocol import authenticate, fail
from .statuses import serialize, visible
from .storage import Config, Database

__all__ = ["router"]

router = APIRouter()


def notification(db: sqlite3.Connection, config: Config, row: sqlite3.Row) -> dict[str, Any]:
    """Embed the actor and, when present, a status viewed by the recipient."""
    data = {
        "id": row["id"],
        "created_at": row["created"],
        "type": row["kind"],
        "account": account(db, config, row["actor"]),
    }
    if row["post"]:
        post = db.execute("SELECT * FROM posts WHERE id=?", (row["post"],)).fetchone()
        if visible(db, post, row["recipient"]):
            data["status"] = serialize(db, config, post, row["recipient"])
    return data


@router.get("/api/v1/notifications")
async def notifications(request: Request, response: Response, db: Database) -> list[dict[str, Any]]:
    """List the calling user's events, preserving notification type filters in links."""
    viewer = authenticate(request, db, "read:notifications")["account"]
    included = request.query_params.getlist("types[]")
    excluded = request.query_params.getlist("exclude_types[]")
    rows = db.execute("SELECT * FROM notifications WHERE recipient=? ORDER BY id DESC", (viewer,))
    items = (
        (row["id"], row) for row in rows if row["kind"] not in excluded and (not included or row["kind"] in included)
    )
    page = paginate(request, response, items, {"types[]": included, "exclude_types[]": excluded}, 80)
    return [notification(db, request.app.state.config, row) for row in page]


@router.get("/api/v1/notifications/{nid}")
async def get_notification(request: Request, db: Database, nid: str) -> dict[str, Any]:
    """Look up an event in the caller's own inbox."""
    viewer = authenticate(request, db, "read:notifications")["account"]
    row = db.execute("SELECT * FROM notifications WHERE recipient=? AND id=?", (viewer, nid)).fetchone()
    if not row:
        fail(404)
    return notification(db, request.app.state.config, row)


@router.post("/api/v1/notifications/clear")
async def clear(request: Request, db: Database) -> dict[str, Any]:
    """Clear only this account's inbox."""
    viewer = authenticate(request, db, "write:notifications")["account"]
    db.execute("DELETE FROM notifications WHERE recipient=?", (viewer,))
    return {}


@router.get("/api/v1/favourites")
@router.get("/api/v1/bookmarks")
async def saved(request: Request, response: Response, db: Database) -> list[dict[str, Any]]:
    """Page by action ID, which is distinct from the embedded status ID."""
    collection = request.url.path.rsplit("/", 1)[1]
    viewer = authenticate(request, db, "read:" + collection)["account"]
    rows = db.execute(
        """SELECT a.id AS cursor,p.* FROM actions a JOIN posts p ON a.post=p.id
                         WHERE a.actor=? AND a.kind=? ORDER BY a.id DESC""",
        (viewer, collection[:-1]),
    )
    items = ((row["cursor"], row) for row in rows if visible(db, row, viewer))
    return [serialize(db, request.app.state.config, row, viewer) for row in paginate(request, response, items, {})]


@router.get("/api/v2/search")
async def search(request: Request, db: Database, q: str = "", type: str = "") -> dict[str, Any]:
    """Search local accounts and the viewer's posts without resolving remote resources."""
    viewer = authenticate(request, db, "read:search")["account"]
    term = q.strip().lower()
    if not term or type not in ("", "accounts", "statuses", "hashtags"):
        fail(400, "invalid search")
    config = request.app.state.config
    users = []
    posts = []
    if type in ("", "accounts"):
        users = [
            account(db, config, row["id"])
            for row in db.execute("SELECT * FROM accounts")
            if term.lstrip("@") in row["username"]
        ]
    if type in ("", "statuses"):
        rows = db.execute(
            "SELECT * FROM posts WHERE author=? AND instr(lower(body),?)>0 ORDER BY id DESC LIMIT 20", (viewer, term)
        )
        posts = [serialize(db, config, row, viewer) for row in rows]
    return {"accounts": users, "statuses": posts, "hashtags": []}
