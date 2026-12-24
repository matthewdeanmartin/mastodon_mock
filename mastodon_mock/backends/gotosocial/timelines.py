"""Opaque ULID pagination for GoToSocial timelines and account listings."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Request, Response

from .accounts import follows, require_account
from .paging import paginate
from .protocol import authenticate
from .statuses import flag, mentioned, serialize, visible
from .storage import Database

__all__ = ["router"]

router = APIRouter(prefix="/api/v1")


def matches(db: sqlite3.Connection, post: sqlite3.Row, viewer: str, path: str, filters: dict[str, str]) -> bool:
    """Filter a candidate before applying the page size."""
    if path.endswith("/public"):
        return bool(post["visibility"] == "public")
    if not visible(db, post, viewer):
        return False
    if path.endswith("/home"):
        return (
            post["author"] == viewer
            or follows(db, viewer, post["author"])
            or any(user["id"] == viewer for user in mentioned(db, post))
        )
    if filters["pinned"] == "true" or filters["only_media"] == "true":
        return False
    if filters["only_public"] == "true" and post["visibility"] != "public":
        return False
    return not (filters["exclude_replies"] == "true" and post["parent"] is not None)


@router.get("/timelines/home")
@router.get("/timelines/public")
@router.get("/accounts/{uid}/statuses")
async def timeline(request: Request, response: Response, db: Database, uid: str = "") -> list[dict[str, Any]]:
    """Follow next/prev links, returning the nearest newer slice for min_id."""
    viewer = authenticate(request, db, "read:statuses")["account"]
    params = request.query_params
    path = request.url.path
    keys: tuple[str, ...] = ("local",)
    if path.endswith("/statuses"):
        require_account(db, uid)
        keys = ("exclude_replies", "exclude_reblogs", "pinned", "only_media", "only_public")
    else:
        uid = ""
    filters = {key: str(flag(params.get(key, "false"))).lower() for key in keys}
    rows = db.execute("SELECT * FROM posts WHERE (?='' OR author=?) ORDER BY id DESC", (uid, uid))
    items = ((post["id"], post) for post in rows if matches(db, post, viewer, path, filters))
    return [serialize(db, request.app.state.config, row, viewer) for row in paginate(request, response, items, filters)]


@router.get("/preferences")
async def preferences(request: Request, db: Database) -> dict[str, Any]:
    """Return local posting and reading defaults."""
    authenticate(request, db, "read:accounts")
    return {
        "posting:default:visibility": "public",
        "posting:default:sensitive": False,
        "posting:default:language": "en",
        "reading:expand:media": "default",
        "reading:expand:spoilers": False,
        "reading:autoplay:gifs": False,
    }
