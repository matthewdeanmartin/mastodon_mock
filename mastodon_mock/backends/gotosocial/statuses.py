"""GoToSocial text posts, reply trees and per-account interactions."""

from __future__ import annotations

import re
import sqlite3
import time
from html import escape
from typing import Any

from fastapi import APIRouter, Request
from markdown_it import MarkdownIt

from .accounts import follows
from .discovery import MAX_CHARS, account
from .protocol import Body, authenticate, fail
from .storage import Config, Database, new_id, notify, timestamp

__all__ = ["flag", "router", "serialize", "visible"]

router = APIRouter(prefix="/api/v1/statuses")
MARKDOWN = MarkdownIt("commonmark", {"html": False}).disable("image")
MENTION = re.compile(r"(?<![\w@])@([a-zA-Z0-9_]+)\b(?!@)")


def flag(value: Any) -> bool:
    """Read a form or JSON boolean."""
    if str(value).lower() in ("1", "true", "t"):
        return True
    if str(value).lower() in ("0", "false", "f", ""):
        return False
    fail(400, "invalid boolean")


def mentioned(db: sqlite3.Connection, post: sqlite3.Row) -> list[sqlite3.Row]:
    """Resolve local mentions, including the original author of a reply."""
    names = {name.lower() for name in MENTION.findall(post["body"])}
    parent = db.execute("SELECT author FROM posts WHERE id=?", (post["parent"],)).fetchone()
    return [
        user
        for user in db.execute("SELECT * FROM accounts")
        if user["username"] in names or (parent and user["id"] == parent[0] and parent[0] != post["author"])
    ]


def visible(db: sqlite3.Connection, post: sqlite3.Row, viewer: str) -> bool:
    """Apply the same read policy to direct fetches, context and timeline entries."""
    if viewer == post["author"] or post["visibility"] in ("public", "unlisted"):
        return True
    if post["visibility"] == "private" and follows(db, viewer, post["author"]):
        return True
    return any(user["id"] == viewer for user in mentioned(db, post))


def fetch(db: sqlite3.Connection, sid: str, viewer: str) -> sqlite3.Row:
    """Hide inaccessible posts behind the same error as missing ones."""
    post: sqlite3.Row | None = db.execute("SELECT * FROM posts WHERE id=?", (sid,)).fetchone()
    if post is None or not visible(db, post, viewer):
        fail(404, "target status not found")
    return post


def policy(visibility: str, owner: bool) -> dict[str, Any]:
    """Describe default interaction permissions, including the viewer's me marker."""
    private = visibility in ("private", "direct")
    viewers = ["author", "followers", "mentioned"] if visibility == "private" else ["author", "mentioned"]
    result = {}
    for action in ("can_favourite", "can_reply", "can_reblog"):
        allowed = ["author"] if action == "can_reblog" else viewers
        automatic = allowed if private else ["public"]
        result[action] = {
            "automatic_approval": automatic + (["me"] if owner or action != "can_reblog" or not private else []),
            "manual_approval": [],
        }
    return result


def serialize(db: sqlite3.Connection, config: Config, post: sqlite3.Row, viewer: str) -> dict[str, Any]:
    """Render the status in the context of the requesting account."""
    sid = post["id"]
    owner = post["author"] == viewer
    author = account(db, config, post["author"])
    parent = db.execute("SELECT author FROM posts WHERE id=?", (post["parent"],)).fetchone()
    actions = {row[0] for row in db.execute("SELECT kind FROM actions WHERE actor=? AND post=?", (viewer, sid))}
    text = post["body"]
    content = (
        MARKDOWN.render(text).strip()
        if post["content_type"] == "text/markdown"
        else ("<p>" + escape(text, quote=False).replace("\n\n", "</p><p>").replace("\n", "<br>") + "</p>")
    )
    data: dict[str, Any] = {
        "id": sid,
        "created_at": post["created"],
        "edited_at": None,
        "in_reply_to_id": post["parent"],
        "in_reply_to_account_id": parent[0] if parent else None,
        "sensitive": bool(post["sensitive"]),
        "spoiler_text": post["spoiler"],
        "visibility": post["visibility"],
        "language": post["language"],
        "uri": f"{config.origin}/users/{author['username']}/statuses/{sid}",
        "url": f"{author['url']}/statuses/{sid}",
        "account": author,
        "replies_count": db.execute("SELECT count(*) FROM posts WHERE parent=?", (sid,)).fetchone()[0],
        "reblogs_count": 0,
        "favourites_count": db.execute(
            "SELECT count(*) FROM actions WHERE post=? AND kind='favourite'", (sid,)
        ).fetchone()[0],
        "favourited": "favourite" in actions,
        "bookmarked": "bookmark" in actions,
        "reblogged": False,
        "muted": False,
        "pinned": False,
        "content": content,
        "reblog": None,
        "media_attachments": [],
        "tags": [],
        "emojis": [],
        "card": None,
        "poll": None,
        "mentions": [
            {
                "id": user["id"],
                "username": user["username"],
                "acct": user["username"],
                "url": f"{config.origin}/@{user['username']}",
            }
            for user in mentioned(db, post)
        ],
        "interaction_policy": policy(post["visibility"], owner),
    }
    if post["local_only"]:
        data["local_only"] = True
    data.update(text=text, content_type=post["content_type"], application={"name": post["application"]})
    return data


@router.post("")
async def publish(request: Request, body: Body, db: Database) -> dict[str, Any]:
    """Create a plain text or Markdown status with optional local delivery."""
    auth = authenticate(request, db, "write:statuses")
    viewer = auth["account"]
    if any(key.startswith(("interaction_policy", "poll", "media_ids", "scheduled_at")) for key in body):
        fail(422, "this mock supports immediate text posts with default policies only")
    text = body.get("status")
    if not isinstance(text, str) or not text.strip():
        fail(400, "status contains no text, media or poll")
    spoiler = str(body.get("spoiler_text", ""))
    if len(text) + len(spoiler) > MAX_CHARS:
        fail(400, "text with spoiler exceed max chars (5000)")
    visibility = body.get("visibility") or "public"
    if visibility not in ("public", "unlisted", "private", "direct"):
        fail(422, "processVisibility: invalid visibility")
    mime = body.get("content_type") or "text/plain"
    if mime not in ("text/plain", "text/markdown"):
        fail(422, "invalid content type")
    parent = str(body.get("in_reply_to_id") or "") or None
    if parent:
        fetch(db, parent, viewer)
    local = flag(body["local_only"]) if "local_only" in body else not flag(body.get("federated", True))
    app = db.execute("SELECT name FROM apps WHERE client=?", (auth["client"],)).fetchone()
    now = time.time_ns() // 1_000_000
    sid = new_id(db, now)
    db.execute(
        "INSERT INTO posts VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            sid,
            viewer,
            text,
            timestamp(now),
            visibility,
            parent,
            local,
            spoiler,
            flag(body.get("sensitive", False)),
            str(body.get("language") or "en"),
            mime,
            app[0] if app else "GoToSocial Mock",
        ),
    )
    created = fetch(db, sid, viewer)
    for user in mentioned(db, created):
        notify(db, user["id"], viewer, "mention", sid)
    return serialize(db, request.app.state.config, created, viewer)


@router.get("/{sid}")
async def get_status(request: Request, db: Database, sid: str) -> dict[str, Any]:
    """Return one visible post."""
    viewer = authenticate(request, db, "read:statuses")["account"]
    return serialize(db, request.app.state.config, fetch(db, sid, viewer), viewer)


@router.delete("/{sid}")
async def delete(request: Request, db: Database, sid: str) -> dict[str, Any]:
    """Return the deleted author's original text."""
    viewer = authenticate(request, db, "write:statuses")["account"]
    post = fetch(db, sid, viewer)
    if post["author"] != viewer:
        fail(404, "target status not found")
    result = serialize(db, request.app.state.config, post, viewer)
    db.execute("DELETE FROM posts WHERE id=?", (sid,))
    return result


@router.get("/{sid}/context")
async def context(request: Request, db: Database, sid: str) -> dict[str, Any]:
    """Return visible ancestors and descendants in chronological order."""
    viewer = authenticate(request, db, "read:statuses")["account"]
    post = fetch(db, sid, viewer)
    config = request.app.state.config
    ancestors = []
    while post["parent"]:
        post = db.execute("SELECT * FROM posts WHERE id=?", (post["parent"],)).fetchone()
        if not post or not visible(db, post, viewer):
            break
        ancestors.append(serialize(db, config, post, viewer))
    children = db.execute(
        """WITH RECURSIVE thread AS (
        SELECT * FROM posts WHERE parent=? UNION ALL
        SELECT p.* FROM posts p JOIN thread t ON p.parent=t.id
    ) SELECT * FROM thread ORDER BY id""",
        (sid,),
    )
    return {
        "ancestors": ancestors[::-1],
        "descendants": [serialize(db, config, row, viewer) for row in children if visible(db, row, viewer)],
    }


@router.post("/{sid}/favourite")
@router.post("/{sid}/unfavourite")
@router.post("/{sid}/bookmark")
@router.post("/{sid}/unbookmark")
async def interact(request: Request, db: Database, sid: str) -> dict[str, Any]:
    """Apply an idempotent account-specific action."""
    action = request.url.path.rsplit("/", 1)[1]
    kind = action.removeprefix("un")
    viewer = authenticate(request, db, f"write:{kind}s")["account"]
    post = fetch(db, sid, viewer)
    if action == kind:
        added = db.execute("INSERT OR IGNORE INTO actions VALUES (?,?,?,?)", (new_id(db), viewer, sid, kind))
        if added.rowcount and kind == "favourite":
            notify(db, post["author"], viewer, kind, sid)
    else:
        db.execute("DELETE FROM actions WHERE actor=? AND post=? AND kind=?", (viewer, sid, kind))
        db.execute("DELETE FROM notifications WHERE actor=? AND post=? AND kind=?", (viewer, sid, kind))
    return serialize(db, request.app.state.config, post, viewer)
