"""GoToSocial instance discovery and account representations."""

from __future__ import annotations

import sqlite3
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response

from .storage import Config, Database

__all__ = ["account", "router"]

router = APIRouter()
VERSION = "0.22.6"
SOURCE = "https://codeberg.org/superseriousbusiness/gotosocial"
MAX_CHARS = 5000


def account(db: sqlite3.Connection, config: Config, uid: str, *, owner: bool = False) -> dict[str, Any]:
    """Render public account fields, adding private settings only for the owner."""
    username = db.execute("SELECT username FROM accounts WHERE id=?", (uid,)).fetchone()[0]
    count, last = db.execute("SELECT count(*),max(created) FROM posts WHERE author=?", (uid,)).fetchone()
    avatar = f"{config.origin}/assets/avatar.svg"
    data: dict[str, Any] = {
        "id": uid,
        "username": username,
        "acct": username,
        "display_name": username.title(),
        "locked": False,
        "discoverable": True,
        "indexable": True,
        "noindex": False,
        "bot": False,
        "group": False,
        "created_at": "2025-01-01T00:00:00.000Z",
        "note": "",
        "url": f"{config.origin}/@{username}",
        "avatar": avatar,
        "avatar_static": avatar,
        "header": avatar,
        "header_static": avatar,
        "statuses_count": count,
        "last_status_at": last[:10] if last else None,
        "emojis": [],
        "fields": [],
        "followers_count": db.execute("SELECT count(*) FROM follows WHERE target=?", (uid,)).fetchone()[0],
        "following_count": db.execute("SELECT count(*) FROM follows WHERE actor=?", (uid,)).fetchone()[0],
    }
    if owner:
        data["source"] = {
            "privacy": "public",
            "web_visibility": "unlisted",
            "web_layout": "microblog",
            "web_include_boosts": True,
            "sensitive": False,
            "language": "en",
            "status_content_type": "text/plain",
            "note": "",
            "fields": [],
            "follow_requests_count": 0,
            "blocks_count": 0,
        }
        data["role"] = {"id": "user", "name": "user", "color": "", "permissions": "0", "highlighted": False}
    return data


@router.get("/assets/avatar.svg", include_in_schema=False)
async def avatar() -> Response:
    """Serve a local placeholder without external image requests."""
    return Response(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<circle cx="32" cy="32" r="32" fill="#6d53ba"/></svg>',
        media_type="image/svg+xml",
    )


@router.get("/.well-known/nodeinfo")
async def discover(request: Request) -> dict[str, Any]:
    """Advertise NodeInfo 2.0 and 2.1."""
    base = request.app.state.config.origin
    return {
        "links": [
            {"rel": f"http://nodeinfo.diaspora.software/ns/schema/{version}", "href": f"{base}/nodeinfo/{version}"}
            for version in ("2.0", "2.1")
        ]
    }


@router.get("/nodeinfo/{version}")
async def nodeinfo(version: str, db: Database) -> dict[str, Any]:
    """Identify the implementation without a Mastodon compatibility version."""
    from .protocol import fail

    if version not in ("2.0", "2.1"):
        fail(404)
    software = {"name": "gotosocial", "version": VERSION}
    if version == "2.1":
        software["repository"] = SOURCE
    return {
        "version": version,
        "software": software,
        "protocols": ["activitypub"],
        "services": {"inbound": [], "outbound": []},
        "metadata": {},
        "openRegistrations": False,
        "usage": {"users": {"total": 3}, "localPosts": db.execute("SELECT count(*) FROM posts").fetchone()[0]},
    }


@router.get("/api/v1/instance/rules")
@router.get("/api/v1/custom_emojis")
async def empty() -> list[Any]:
    """The local fixture has no custom emoji or rules."""
    return []


@router.get("/api/v1/instance")
@router.get("/api/v2/instance")
async def instance(request: Request, db: Database) -> dict[str, Any]:
    """Keep the two discovery contracts distinct."""
    config: Config = request.app.state.config
    domain = urlsplit(config.origin).netloc
    stream = config.origin.replace("http", "ws", 1)
    thumbnail = f"{config.origin}/assets/avatar.svg"
    media = {
        "supported_mime_types": ["image/jpeg", "image/png", "video/mp4"],
        "image_size_limit": 41943040,
        "image_matrix_limit": 2147483647,
        "video_size_limit": 41943040,
        "video_frame_rate_limit": 2147483647,
        "video_matrix_limit": 2147483647,
    }
    settings: dict[str, Any] = {
        "statuses": {
            "max_characters": MAX_CHARS,
            "max_media_attachments": 6,
            "characters_reserved_per_url": 25,
            "supported_mime_types": ["text/plain", "text/markdown"],
        },
        "accounts": {"allow_custom_css": True, "max_featured_tags": 10, "max_profile_fields": 8},
        "media_attachments": media,
        "emojis": {"emoji_size_limit": 51200},
        "polls": {"max_options": 6, "max_characters_per_option": 50, "min_expiration": 300, "max_expiration": 2629746},
    }
    data: dict[str, Any] = {
        "version": VERSION,
        "title": "GoToSocial Mock",
        "description": "<p>Local test instance</p>",
        "account_domain": config.account_domain or domain,
        "languages": ["en"],
        "configuration": settings,
        "rules": [],
    }
    if request.url.path == "/api/v1/instance":
        return {
            **data,
            "uri": domain,
            "thumbnail": thumbnail,
            "max_toot_chars": MAX_CHARS,
            "short_description": "Local test instance",
            "email": "",
            "registrations": False,
            "approval_required": True,
            "invites_enabled": False,
            "urls": {"streaming_api": stream},
            "stats": {
                "domain_count": 0,
                "user_count": 3,
                "status_count": db.execute("SELECT count(*) FROM posts").fetchone()[0],
            },
        }
    media["description_limit"] = 500
    settings.update(
        urls={"streaming": stream, "about": config.origin + "/about", "privacy_policy": None, "terms_of_service": None},
        translation={"enabled": False},
        vapid={"public_key": "VAPID_PUBLIC_KEY_PLACEHOLDER"},
    )
    return {
        **data,
        "domain": domain,
        "source_url": SOURCE,
        "thumbnail": {"url": thumbnail},
        "contact": {"email": ""},
        "usage": {"users": {"active_month": 3}},
        "registrations": {
            "enabled": False,
            "approval_required": True,
            "reason_required": True,
            "message": None,
            "min_age": None,
        },
    }
