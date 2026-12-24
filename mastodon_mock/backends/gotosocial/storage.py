"""SQLite storage owned exclusively by the GoToSocial backend."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Request

__all__ = ["Config", "Database", "new_id", "notify", "open_database", "reset", "seeded_token", "timestamp"]

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
SCHEMA = """
CREATE TABLE clock (value INTEGER NOT NULL);
CREATE TABLE accounts (id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL);
CREATE TABLE notifications (id TEXT PRIMARY KEY, recipient TEXT, actor TEXT, kind TEXT,
                            post TEXT REFERENCES posts(id) ON DELETE CASCADE, created TEXT);
CREATE TABLE follows (actor TEXT, target TEXT, PRIMARY KEY(actor,target));
CREATE TABLE apps (id TEXT PRIMARY KEY, name TEXT, client TEXT UNIQUE, secret TEXT, redirects TEXT, scopes TEXT);
CREATE TABLE codes (code TEXT PRIMARY KEY, client TEXT, account TEXT, redirect TEXT, scopes TEXT, expires INTEGER,
                    challenge TEXT);
CREATE TABLE tokens (token TEXT PRIMARY KEY, client TEXT, account TEXT, scopes TEXT, created INTEGER);
CREATE TABLE posts (id TEXT PRIMARY KEY, author TEXT, body TEXT, created TEXT, visibility TEXT,
                    parent TEXT, local_only INTEGER, spoiler TEXT, sensitive INTEGER, language TEXT,
                    content_type TEXT, application TEXT);
CREATE INDEX posts_by_author ON posts(author, id);
CREATE INDEX replies ON posts(parent);
CREATE TABLE actions (id TEXT UNIQUE, actor TEXT, post TEXT REFERENCES posts(id) ON DELETE CASCADE, kind TEXT,
                      PRIMARY KEY(actor,post,kind));
"""


@dataclass(frozen=True)
class Config:
    """GoToSocial server settings, independent of Mastodon configuration."""

    origin: str = "http://localhost:3001"
    account_domain: str = ""
    database: str = ":memory:"
    demo: bool = False


def timestamp(milliseconds: int) -> str:
    """Format timestamps as returned by the client API."""
    return datetime.fromtimestamp(milliseconds / 1000, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_id(db: sqlite3.Connection, milliseconds: int | None = None) -> str:
    """Use a persistent monotonic counter for the low bits of a sortable ULID."""
    now = milliseconds if milliseconds is not None else time.time_ns() // 1_000_000
    serial = db.execute("UPDATE clock SET value=max(value+1, ?) RETURNING value", (now << 12,)).fetchone()[0]
    value = ((serial >> 12) << 80) | ((serial & 4095) << 64) | 0xABCDEF
    return "".join(ALPHABET[(value >> shift) & 31] for shift in range(125, -1, -5))


def seeded_token(username: str) -> str:
    """Resolve a local GoToSocial test user."""
    if username not in ("alice", "bob", "carol"):
        raise LookupError(f"No GoToSocial fixture named {username!r}")
    return f"gts_{username}"


def notify(db: sqlite3.Connection, recipient: str, actor: str, kind: str, post: str | None = None) -> None:
    """Record a local interaction atomically with its originating write."""
    if actor != recipient:
        now = time.time_ns() // 1_000_000
        db.execute(
            "INSERT INTO notifications VALUES (?,?,?,?,?,?)",
            (new_id(db, now), recipient, actor, kind, post, timestamp(now)),
        )


def reset(db: sqlite3.Connection, demo: bool) -> None:
    """Reset only this instance and restore repeatable local fixtures."""
    for table in ("notifications", "posts", "follows", "accounts", "apps", "codes", "tokens", "clock"):
        db.execute("DELETE FROM " + table)  # nosec B608 - fixed internal table list
    db.execute("INSERT INTO clock VALUES (0)")
    epoch = 1_735_689_600_000
    users = []
    for name in ("alice", "bob", "carol"):
        uid = new_id(db, epoch)
        users.append(uid)
        db.execute("INSERT INTO accounts VALUES (?,?)", (uid, name))
        db.execute(
            "INSERT INTO tokens VALUES (?,NULL,?,'read write follow',?)", (seeded_token(name), uid, epoch // 1000)
        )
    db.executemany("INSERT INTO follows VALUES (?,?)", [(users[0], users[1]), (users[1], users[0])])
    if demo:
        for index in range(48):
            db.execute(
                "INSERT INTO posts VALUES (?,?,?,?, 'public', NULL, ?, '', 0, 'en','text/plain','Demo')",
                (new_id(db, epoch), users[index % 2], f"Demo post {index+1}", timestamp(epoch), index % 5 == 0),
            )


def open_database(config: Config) -> sqlite3.Connection:
    """Refuse foreign databases before any writes, even on initial startup."""
    db = sqlite3.connect(config.database, check_same_thread=False)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN IMMEDIATE")
            marker = db.execute("PRAGMA application_id").fetchone()[0]
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if marker == 0x475453 and version == 1:
                return db
            if marker or version or db.execute("SELECT 1 FROM sqlite_master").fetchone():
                raise ValueError("Expected a new file or a GoToSocial mock database (schema 1)")
            for statement in SCHEMA.strip().rstrip(";").split(";"):
                db.execute(statement)
            db.execute("PRAGMA application_id=0x475453")
            db.execute("PRAGMA user_version=1")
            reset(db, config.demo)
    except BaseException:
        db.close()
        raise
    return db


async def transaction(request: Request) -> AsyncIterator[sqlite3.Connection]:
    """Serialize access to an instance's connection and roll back failed requests."""
    lock: asyncio.Lock = request.app.state.lock
    async with lock:
        db: sqlite3.Connection = request.app.state.db
        with db:
            yield db


Database = Annotated[sqlite3.Connection, Depends(transaction)]
