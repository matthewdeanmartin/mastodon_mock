"""Serialize ``Account`` ORM rows to Mastodon ``Account`` JSON."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mastodon_mock.config import MastodonMockConfig
from mastodon_mock.db.models import Account, Relationship, Status
from mastodon_mock.serializers.common import (
    account_acct,
    iso,
    placeholder_avatar,
    placeholder_header,
    profile_url,
    sid,
)
from mastodon_mock.versioning import api_version_for

if TYPE_CHECKING:
    from mastodon_mock.serializers.batch import BatchContext


def _followers_count(session: Session, account_id: int) -> int:
    """Count accounts that follow ``account_id``."""
    return (
        session.scalar(
            select(func.count())
            .select_from(Relationship)
            .where(Relationship.target_account_id == account_id, Relationship.following.is_(True))
        )
        or 0
    )


def _following_count(session: Session, account_id: int) -> int:
    """Count accounts ``account_id`` follows."""
    return (
        session.scalar(
            select(func.count())
            .select_from(Relationship)
            .where(Relationship.source_account_id == account_id, Relationship.following.is_(True))
        )
        or 0
    )


def _statuses_count(session: Session, account_id: int) -> int:
    """Count non-direct statuses authored by ``account_id``."""
    return (
        session.scalar(
            select(func.count())
            .select_from(Status)
            .where(Status.account_id == account_id, Status.visibility != "direct")
        )
        or 0
    )


def _last_status_at(session: Session, account_id: int) -> Any:
    """Return the timestamp of the account's most recent status, or ``None``."""
    return session.scalar(select(func.max(Status.created_at)).where(Status.account_id == account_id))


def account_state(account: Account) -> dict[str, Any]:
    """Report the first nonfunctional account condition in Mastodon precedence order."""
    conditions = (
        (not account.confirmed, "pending_confirmation", "Your email address is not confirmed"),
        (not account.approved, "pending_approval", "Your account is awaiting approval"),
        (account.requested_deletion_at is not None, "account_deleted", "Your account has been deleted"),
        (account.suspended, "account_suspended", "Your account is suspended"),
        (account.disabled, "login_disabled", "Your login is currently disabled"),
    )
    code, message = next(((code, message) for present, code, message in conditions if present), (None, None))
    return {
        "functional": code is None,
        "confirmed": account.confirmed,
        "approved": account.approved,
        "error_code": code,
        "error": message,
    }


def serialize_account(
    session: Session,
    account: Account,
    config: MastodonMockConfig,
    *,
    with_source: bool = False,
    ctx: BatchContext | None = None,
) -> dict[str, Any]:
    """Serialize an account. Set ``with_source`` for ``verify_credentials``.

    When ``ctx`` is supplied and covers this account, the follower/following/status
    counts come from precomputed batch aggregates instead of per-row queries (F1),
    and the finished dict is memoized per page so a recurring author (e.g. every row
    of an ``account_statuses`` page) is serialized only once.
    """
    # The cached dict is the base Account shape; the ``with_source`` variant adds
    # fields and an extra query and is never serialized in a list, so skip the memo.
    if ctx is not None and not with_source:
        cached = ctx.account_json.get(account.id)
        if cached is not None:
            return cached

    acct = account_acct(account.username, account.domain)
    scheme = config.url_scheme or "https"
    url = profile_url(config.domain, acct, scheme=scheme)
    avatar = account.avatar_url or placeholder_avatar(config.domain, acct, scheme=scheme)
    header = account.header_url or placeholder_header(config.domain, acct, scheme=scheme)

    if ctx is not None and account.id in ctx.accounts_loaded:
        followers = ctx.followers_count.get(account.id, 0)
        following = ctx.following_count.get(account.id, 0)
        statuses = ctx.statuses_count.get(account.id, 0)
        last_status = ctx.last_status_at.get(account.id)
    else:
        followers = _followers_count(session, account.id)
        following = _following_count(session, account.id)
        statuses = _statuses_count(session, account.id)
        last_status = _last_status_at(session, account.id)

    data: dict[str, Any] = {
        "id": sid(account.id),
        "username": account.username,
        "acct": acct,
        "display_name": account.display_name,
        "locked": account.locked,
        "bot": account.bot,
        "discoverable": account.discoverable,
        "group": account.group,
        "created_at": iso(account.created_at),
        "note": account.note,
        "url": url,
        "uri": url,
        "avatar": avatar,
        "avatar_static": avatar,
        "avatar_description": account.avatar_description,
        "header": header,
        "header_static": header,
        "header_description": account.header_description,
        "followers_count": followers,
        "following_count": following,
        "statuses_count": statuses,
        "last_status_at": iso(last_status),
        "emojis": [],
        "fields": account.fields or [],
        "indexable": account.indexable,
        "hide_collections": account.hide_collections,
        "attribution_domains": [],
        "noindex": None,
        "roles": [],
        "moved": None,
        "suspended": account.suspended or None,
        "limited": account.silenced or None,
    }

    if account.invalid_handle and account.domain is not None:
        data["invalid_handle"] = True
        data["username"] = str(account.id)
        data["acct"] = f"{account.id}@handle.invalid"

    if with_source:
        follow_requests_count = (
            session.scalar(
                select(func.count())
                .select_from(Relationship)
                .join(Account, Account.id == Relationship.source_account_id)
                .where(
                    Relationship.target_account_id == account.id,
                    Relationship.requested_by.is_(True),
                    Account.suspended.is_(False),
                    Account.requested_deletion_at.is_(None),
                )
            )
            or 0
        )
        data["source"] = {
            "attribution_domains": [],
            "privacy": account.default_privacy,
            "sensitive": account.default_sensitive,
            "language": account.default_language,
            "note": account.note,
            "fields": account.fields or [],
            "follow_requests_count": min(follow_requests_count, 40),
            "discoverable": account.discoverable,
            "indexable": account.indexable,
            "hide_collections": account.hide_collections,
        }
        if api_version_for(config.mocked_version) >= 12:
            data["state"] = account_state(account)
        data["role"] = _credential_role(account.role)
        # with_source variant is request-specific; never memoized.
        return data

    if ctx is not None:
        ctx.account_json[account.id] = data

    return data


# Coarse role → Role-entity mapping for CredentialAccount.role. Mirrors the admin
# serializer's table but kept local to avoid an import cycle (admin imports this module).
# Ordinary users get the default "everyone" role (id -99), matching real
# Mastodon 4.x — the Role schema requires an object here, not null.
_STAFF_ROLE_IDS = {"moderator": "1", "admin": "3", "owner": "0"}


def _credential_role(role: str) -> dict[str, Any]:
    """The ``Role`` entity for ``verify_credentials``."""
    if role not in _STAFF_ROLE_IDS:
        return {"id": "-99", "name": "", "permissions": "0", "color": "", "highlighted": False}
    return {
        "id": _STAFF_ROLE_IDS[role],
        "name": role.capitalize(),
        "permissions": "1048575" if role in ("admin", "owner") else "65536",
        "color": "",
        "highlighted": True,
    }
