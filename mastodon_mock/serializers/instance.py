"""Build instance metadata responses (v1, v2, nodeinfo)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mastodon_mock.config import MastodonMockConfig
from mastodon_mock.db.models import Account, Status
from mastodon_mock.serializers.accounts import serialize_account
from mastodon_mock.versioning import api_version_for

# Roles that qualify an account as the instance's public contact. Highest
# privilege first so an owner is preferred over a plain admin/moderator.
_CONTACT_ROLE_PRIORITY = ("owner", "admin", "moderator")

# The advertised status length limit. The write path enforces the *same*
# constant (see routers/statuses.py) so the mock can't claim 500 in instance
# metadata while silently accepting longer posts.
# Public test fixture only. The mock never sends encrypted push messages.
VAPID_PUBLIC_KEY = "BJJEXQsiXae76NNKHbMODz0zyc8qsorsOfHw9fUIYWHw2AtPnplk7jFO_G93yPwTedWHyp4tGiTBQ1ePNQEqlEc"
MAX_COLLECTION_ITEMS = 25
MAX_COLLECTION_NAME_LENGTH = 40
MAX_COLLECTION_DESCRIPTION_LENGTH = 100
MAX_STATUS_CHARACTERS = 500
MAX_MEDIA_ATTACHMENTS = 4

_STATUS_CONFIG = {
    "max_characters": MAX_STATUS_CHARACTERS,
    "max_media_attachments": MAX_MEDIA_ATTACHMENTS,
    "characters_reserved_per_url": 23,
}
_MEDIA_CONFIG = {
    "supported_mime_types": ["image/jpeg", "image/png", "image/gif", "image/webp", "video/mp4"],
    "image_size_limit": 10485760,
    "image_matrix_limit": 16777216,
    "video_size_limit": 41943040,
    "video_frame_rate_limit": 60,
    "video_matrix_limit": 2304000,
}
# configuration.accounts — required by both the V1Instance and Instance (v2)
# schemas; values match real Mastodon defaults.
_ACCOUNTS_CONFIG = {
    "max_featured_tags": 10,
    "max_pinned_statuses": 5,
}
_POLL_CONFIG = {
    "max_options": 4,
    "max_characters_per_option": 50,
    "min_expiration": 300,
    "max_expiration": 2629746,
}


def _contact_account(session: Session, config: MastodonMockConfig) -> dict[str, Any] | None:
    """Serialize the instance's public contact account, or ``None`` if no accounts exist.

    Prefers the highest-privilege staff account (owner > admin > moderator); failing
    that, falls back to the oldest account so a populated instance always advertises
    *someone*, matching real Mastodon (which always has a contact account set).
    """
    for role in _CONTACT_ROLE_PRIORITY:
        account = session.scalars(select(Account).where(Account.role == role).order_by(Account.id).limit(1)).first()
        if account is not None:
            return serialize_account(session, account, config)

    account = session.scalars(select(Account).order_by(Account.id).limit(1)).first()
    if account is not None:
        return serialize_account(session, account, config)
    return None


def _counts(session: Session) -> tuple[int, int]:
    """Return (user_count, status_count) computed live from the DB."""
    user_count = session.scalar(select(func.count()).select_from(Account)) or 0
    status_count = session.scalar(select(func.count()).select_from(Status)) or 0
    return user_count, status_count


def serialize_instance_v1(session: Session, config: MastodonMockConfig) -> dict[str, Any]:
    """Build the ``/api/v1/instance`` response."""
    user_count, status_count = _counts(session)
    return {
        "uri": config.domain,
        "title": config.title,
        "short_description": config.description,
        "description": config.description,
        "email": config.email,
        "version": config.mocked_version,
        "urls": {"streaming_api": config.streaming_url if config.streaming.enabled else None},
        "stats": {"user_count": user_count, "status_count": status_count, "domain_count": 1},
        "thumbnail": None,
        "languages": ["en"],
        "registrations": config.registrations_enabled,
        "approval_required": config.registration_approval_required,
        "invites_enabled": False,
        "configuration": {
            "accounts": _ACCOUNTS_CONFIG,
            "statuses": _STATUS_CONFIG,
            "media_attachments": _MEDIA_CONFIG,
            "polls": _POLL_CONFIG,
        },
        "contact_account": _contact_account(session, config),
        "rules": serialize_rules(config),
    }


def serialize_instance_v2(session: Session, config: MastodonMockConfig) -> dict[str, Any]:
    """Build the ``/api/v2/instance`` response (includes ``api_versions``)."""
    user_count, _ = _counts(session)
    return {
        "domain": config.domain,
        "title": config.title,
        "version": config.mocked_version,
        "source_url": "https://github.com/matthewdeanmartin/mastodon_mock",
        "description": config.description,
        "usage": {"users": {"active_month": user_count}},
        # The Instance schema requires thumbnail.url to be a string; point at the
        # deterministic generated header art the app actually serves.
        "thumbnail": {"url": f"{config.base_url}/headers/generated/instance.svg"},
        "languages": ["en"],
        "configuration": {
            "accounts": {
                **_ACCOUNTS_CONFIG,
                "max_display_name_length": 40,
                "max_note_length": 500,
                "max_avatar_description_length": 150,
                "max_header_description_length": 150,
                "max_profile_fields": 4,
                "profile_field_name_limit": 255,
                "profile_field_value_limit": 255,
            },
            "vapid": {"public_key": VAPID_PUBLIC_KEY},
            "collections": {
                "max_items": MAX_COLLECTION_ITEMS,
                "max_name_length": MAX_COLLECTION_NAME_LENGTH,
                "max_description_length": MAX_COLLECTION_DESCRIPTION_LENGTH,
            },
            "urls": {
                "streaming": config.streaming_url if config.streaming.enabled else None,
                "about": f"{config.base_url}/about",
            },
            "statuses": _STATUS_CONFIG,
            "media_attachments": {**_MEDIA_CONFIG, "description_limit": 10_000},
            "polls": _POLL_CONFIG,
            "translation": {"enabled": config.translation_enabled},
            "timelines_access": {
                name: {"local": "public", "remote": "public"}
                for name in ("live_feeds", "hashtag_feeds", "trending_link_feeds")
            },
            "limited_federation": False,
        },
        "registrations": {
            "enabled": config.registrations_enabled,
            "approval_required": config.registration_approval_required,
            "message": None,
        },
        "contact": {"email": config.email, "account": _contact_account(session, config)},
        "rules": serialize_rules(config),
        "icon": [],
        "api_versions": {"mastodon": api_version_for(config.mocked_version)},
    }


def serialize_nodeinfo(session: Session, config: MastodonMockConfig) -> dict[str, Any]:
    """Build the nodeinfo 2.0 document."""
    user_count, status_count = _counts(session)
    return {
        "version": "2.0",
        "software": {"name": "mastodon", "version": config.mocked_version},
        "protocols": ["activitypub"],
        "services": {"outbound": [], "inbound": []},
        "usage": {"users": {"total": user_count}, "localPosts": status_count},
        "openRegistrations": True,
        "metadata": {},
    }


def serialize_rules(config: MastodonMockConfig) -> list[dict[str, Any]]:
    """Serialize configured instance rules."""
    return [{"id": str(i + 1), "text": text, "hint": "", "translations": {}} for i, text in enumerate(config.rules)]
