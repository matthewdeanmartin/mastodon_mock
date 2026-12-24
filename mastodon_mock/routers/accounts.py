"""Accounts endpoints (read + write). See docs/reference/coverage.md."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response, UploadFile
from sqlalchemy import and_, or_, select

from mastodon_mock.db.models import (
    Account,
    Relationship,
    Status,
    StatusMention,
    StatusTag,
    UserList,
    UserListAccount,
    utcnow,
)
from mastodon_mock.deps import Config, CurrentAccount, CurrentToken, DbSession, RequiredAccount, require_account
from mastodon_mock.pagination import clamp_limit, clamp_offset, paginate, parse_db_id
from mastodon_mock.routers.helpers import PageQuery, array_query, read_body, set_link_header, truthy
from mastodon_mock.routers.tags import featured_tags_for
from mastodon_mock.serializers.accounts import account_state, serialize_account
from mastodon_mock.serializers.misc import serialize_list
from mastodon_mock.serializers.relationships import serialize_relationship
from mastodon_mock.serializers.statuses import serialize_status_list
from mastodon_mock.services import (
    do_follow,
    do_unfollow,
    find_relationship,
    get_or_create_relationship,
)
from mastodon_mock.streaming_events import flush_stream_notifications
from mastodon_mock.versioning import api_version_for

router = APIRouter(tags=["accounts"])


def _get_account_or_404(db: DbSession, account_id: str) -> Account:
    """Fetch an account by id or raise 404."""
    pid = parse_db_id(account_id)
    account = db.get(Account, pid) if pid is not None else None
    if account is None or account.requested_deletion_at is not None:
        raise HTTPException(status_code=404, detail="Record not found")
    return account


# --- Reads ---


@router.get("/api/v1/accounts/verify_credentials")
def verify_credentials(
    account: CurrentAccount, db: DbSession, config: Config, token: CurrentToken, allow_nonfunctional: bool = False
) -> dict[str, Any]:
    """Allow a signed-in 5.0 client to inspect pending or restricted account state."""
    if account is None and token is not None and allow_nonfunctional and api_version_for(config.mocked_version) >= 12:
        raise HTTPException(422, "This method requires an authenticated user")
    if api_version_for(config.mocked_version) >= 12 and account is not None:
        state = account_state(account)
        if config.moderation.enforce_actions and not allow_nonfunctional and not state["functional"]:
            raise HTTPException(403, state["error"])
    else:
        account = require_account(account, config)
    return serialize_account(db, account, config, with_source=True)


@router.get("/api/v1/accounts/relationships")
def account_relationships(
    request: Request,
    db: DbSession,
    account: RequiredAccount,
) -> list[dict[str, Any]]:
    """Return relationships from the authed account to each requested account."""
    out = []
    for raw in array_query(request, "id"):
        target_id = parse_db_id(raw)
        if target_id is None:
            continue
        rel = find_relationship(db, account.id, target_id)
        out.append(serialize_relationship(db, target_id, rel, source_id=account.id))
    return out


@router.get("/api/v1/accounts/search")
def account_search(
    db: DbSession,
    config: Config,
    account: CurrentAccount,
    q: str,
    limit: int = 40,
    following: bool = False,
    resolve: bool = False,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Substring search over username/display_name/acct."""
    return _search_accounts(db, config, q, limit, offset, following, account)


@router.get("/api/v1/accounts/lookup")
def account_lookup(db: DbSession, config: Config, acct: str) -> dict[str, Any]:
    """Exact ``acct`` lookup (no webfinger)."""
    username, _, domain = acct.lstrip("@").partition("@")
    stmt = select(Account).where(Account.username == username)
    stmt = stmt.where(Account.domain == (domain or None))
    found = db.scalar(stmt)
    if found is None:
        raise HTTPException(status_code=404, detail="Record not found")
    from mastodon_mock.moderation import account_is_discoverable

    if not account_is_discoverable(db, found, config):
        raise HTTPException(status_code=404, detail="Record not found")
    return serialize_account(db, found, config)


async def _ids_from_query_or_json(request: Request) -> list[str]:
    """Collect ``id``/``id[]`` ids from the query string or a JSON body.

    ``account_familiar_followers`` is the odd one out: Mastodon.py sends its ids in
    a JSON body (``use_json=True``) on a GET, so query parsing alone misses them.
    """
    ids = array_query(request, "id")
    if ids:
        return ids
    try:
        body = await request.json()
    except Exception:
        return []
    raw_ids = body.get("id") if isinstance(body, dict) else None
    if raw_ids is None:
        return []
    if not isinstance(raw_ids, list):
        raw_ids = [raw_ids]
    return [str(x) for x in raw_ids]


@router.get("/api/v1/accounts/familiar_followers")
async def account_familiar_followers(
    request: Request,
    db: DbSession,
    config: Config,
    account: RequiredAccount,
) -> list[dict[str, Any]]:
    """Return, per requested account, followers shared with the authed user."""
    my_followers = {
        r.source_account_id
        for r in db.scalars(
            select(Relationship).where(Relationship.target_account_id == account.id, Relationship.following.is_(True))
        ).all()
    }
    out = []
    for raw in await _ids_from_query_or_json(request):
        target_id = parse_db_id(raw)
        if target_id is None:
            continue
        their_followers = {
            r.source_account_id
            for r in db.scalars(
                select(Relationship).where(
                    Relationship.target_account_id == target_id, Relationship.following.is_(True)
                )
            ).all()
        }
        common = my_followers & their_followers
        accounts = [db.get(Account, aid) for aid in common]
        out.append(
            {
                "id": str(target_id),
                "accounts": [serialize_account(db, a, config) for a in accounts if a is not None],
            }
        )
    return out


@router.get("/api/v1/accounts")
def accounts_many(
    request: Request,
    db: DbSession,
    config: Config,
) -> list[dict[str, Any]]:
    """Fetch multiple accounts by ``id[]``."""
    out = []
    for raw in array_query(request, "id"):
        pid = parse_db_id(raw)
        acc = db.get(Account, pid) if pid is not None else None
        if acc is not None and acc.requested_deletion_at is None:
            out.append(serialize_account(db, acc, config))
    return out


@router.get("/api/v1/accounts/{account_id}")
def get_account(account_id: str, db: DbSession, config: Config) -> dict[str, Any]:
    """Fetch a single account."""
    acc = _get_account_or_404(db, account_id)
    return serialize_account(db, acc, config)


@router.get("/api/v1/accounts/{account_id}/statuses")
def account_statuses(
    account_id: str,
    request: Request,
    response: Response,
    db: DbSession,
    config: Config,
    viewer: CurrentAccount,
    params: PageQuery,
    only_media: bool = False,
    pinned: bool = False,
    exclude_replies: bool = False,
    exclude_reblogs: bool = False,
    exclude_direct: bool = False,
    tagged: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch an account's statuses with filters + pagination."""
    acc = _get_account_or_404(db, account_id)
    from mastodon_mock.db.models import MediaAttachment, Pin

    query = select(Status).where(Status.account_id == acc.id)
    query = _filter_account_statuses_visible_to(query, viewer)
    if exclude_replies:
        query = query.where(Status.in_reply_to_id.is_(None))
    if exclude_reblogs:
        query = query.where(Status.reblog_of_id.is_(None))
    if exclude_direct:
        query = query.where(Status.visibility != "direct")
    if only_media:
        query = query.where(
            Status.id.in_(select(MediaAttachment.status_id).where(MediaAttachment.status_id.is_not(None)))
        )
    if pinned:
        query = query.where(Status.id.in_(select(Pin.status_id).where(Pin.account_id == acc.id)))
    if tagged:
        query = query.where(Status.id.in_(select(StatusTag.status_id).where(StatusTag.name == tagged.lower())))

    page = paginate(
        db,
        query,
        Status.id,
        max_id=params.max_id,
        min_id=params.min_id,
        since_id=params.since_id,
        limit=params.limit,
    )
    set_link_header(request, response, page, dict(request.query_params))
    return serialize_status_list(db, list(page.items), config, viewer, filter_context="account")


def _filter_account_statuses_visible_to(query: Any, viewer: Account | None) -> Any:
    """Apply Mastodon profile-timeline visibility rules to a status query."""
    public_profile = Status.visibility.in_(("public", "unlisted"))
    if viewer is None:
        return query.where(public_profile)

    followed_accounts = select(Relationship.target_account_id).where(
        Relationship.source_account_id == viewer.id,
        Relationship.following.is_(True),
    )
    mentioned_statuses = select(StatusMention.status_id).where(StatusMention.account_id == viewer.id)
    return query.where(
        or_(
            public_profile,
            Status.account_id == viewer.id,
            and_(
                Status.visibility == "private",
                or_(Status.account_id.in_(followed_accounts), Status.id.in_(mentioned_statuses)),
            ),
            and_(Status.visibility == "direct", Status.id.in_(mentioned_statuses)),
        )
    )


@router.get("/api/v1/accounts/{account_id}/following")
def account_following(
    account_id: str,
    request: Request,
    response: Response,
    db: DbSession,
    config: Config,
    params: PageQuery,
) -> list[dict[str, Any]]:
    """Fetch accounts the given account follows."""
    acc = _get_account_or_404(db, account_id)
    query = (
        select(Account)
        .join(Relationship, Relationship.target_account_id == Account.id)
        .where(Relationship.source_account_id == acc.id, Relationship.following.is_(True))
    )
    page = paginate(
        db, query, Account.id, max_id=params.max_id, min_id=params.min_id, since_id=params.since_id, limit=params.limit
    )
    set_link_header(request, response, page)
    return [serialize_account(db, a, config) for a in page.items]


@router.get("/api/v1/accounts/{account_id}/followers")
def account_followers(
    account_id: str,
    request: Request,
    response: Response,
    db: DbSession,
    config: Config,
    params: PageQuery,
) -> list[dict[str, Any]]:
    """Fetch accounts that follow the given account."""
    acc = _get_account_or_404(db, account_id)
    query = (
        select(Account)
        .join(Relationship, Relationship.source_account_id == Account.id)
        .where(Relationship.target_account_id == acc.id, Relationship.following.is_(True))
    )
    page = paginate(
        db, query, Account.id, max_id=params.max_id, min_id=params.min_id, since_id=params.since_id, limit=params.limit
    )
    set_link_header(request, response, page)
    return [serialize_account(db, a, config) for a in page.items]


@router.get("/api/v1/accounts/{account_id}/lists")
def account_lists(account_id: str, db: DbSession, account: RequiredAccount) -> list[dict[str, Any]]:
    """Lists owned by the authed user that the given account is a member of."""
    acc = _get_account_or_404(db, account_id)
    lists = db.scalars(
        select(UserList)
        .join(UserListAccount, UserListAccount.list_id == UserList.id)
        .where(UserList.account_id == account.id, UserListAccount.account_id == acc.id)
    ).all()
    return [serialize_list(ul) for ul in lists]


@router.get("/api/v1/accounts/{account_id}/featured_tags")
def account_featured_tags(account_id: str, db: DbSession, config: Config) -> list[dict[str, Any]]:
    """Featured tags for the given account (see routers/tags.py for the writes)."""
    target = _get_account_or_404(db, account_id)
    return featured_tags_for(db, config, target)


@router.get("/api/v1/accounts/{account_id}/endorsements")
def account_endorsements(account_id: str, db: DbSession, config: Config) -> list[dict[str, Any]]:
    """Accounts that the given account is currently featuring on their profile."""
    target = _get_account_or_404(db, account_id)
    accounts = db.scalars(
        select(Account)
        .join(Relationship, Relationship.target_account_id == Account.id)
        .where(Relationship.source_account_id == target.id, Relationship.endorsed.is_(True))
    ).all()
    return [serialize_account(db, a, config) for a in accounts]


@router.get("/api/v1/accounts/{account_id}/identity_proofs")
def account_identity_proofs(account_id: str, db: DbSession) -> list[Any]:
    """Deprecated since Mastodon 3.5.0; always returns an empty array."""
    _get_account_or_404(db, account_id)
    return []


# --- Writes ---


@router.post("/api/v1/accounts/{account_id}/follow")
async def follow(
    request: Request,
    account_id: str,
    db: DbSession,
    config: Config,
    account: RequiredAccount,
) -> dict[str, Any]:
    """Follow an account (or send a follow request to a locked one)."""
    target = _get_account_or_404(db, account_id)
    rel = do_follow(db, account, target)
    body = await read_body(request)
    if "reblogs" in body:
        rel.showing_reblogs = truthy(body["reblogs"])
    db.commit()
    flush_stream_notifications(request.app, db, config)
    return serialize_relationship(db, target.id, rel, source_id=account.id)


@router.post("/api/v1/accounts/{account_id}/unfollow")
def unfollow(account_id: str, db: DbSession, account: RequiredAccount) -> dict[str, Any]:
    """Unfollow an account."""
    target = _get_account_or_404(db, account_id)
    rel = do_unfollow(db, account, target)
    db.commit()
    return serialize_relationship(db, target.id, rel, source_id=account.id)


@router.post("/api/v1/accounts/{account_id}/remove_from_followers")
def remove_from_followers(account_id: str, db: DbSession, account: RequiredAccount) -> dict[str, Any]:
    """Remove the given account from the authed user's followers."""
    target = _get_account_or_404(db, account_id)
    their = find_relationship(db, target.id, account.id)
    if their is not None:
        their.following = False
    mine = get_or_create_relationship(db, account.id, target.id)
    mine.followed_by = False
    db.commit()
    return serialize_relationship(db, target.id, mine, source_id=account.id)


@router.post("/api/v1/accounts/{account_id}/block")
def block(account_id: str, db: DbSession, account: RequiredAccount) -> dict[str, Any]:
    """Block an account, clearing any follow edges between the two."""
    target = _get_account_or_404(db, account_id)
    forward = get_or_create_relationship(db, account.id, target.id)
    backward = get_or_create_relationship(db, target.id, account.id)
    forward.blocking = True
    forward.following = False
    forward.requested = False
    forward.followed_by = False
    backward.blocked_by = True
    backward.following = False
    backward.requested = False
    backward.followed_by = False
    db.commit()
    return serialize_relationship(db, target.id, forward, source_id=account.id)


@router.post("/api/v1/accounts/{account_id}/unblock")
def unblock(account_id: str, db: DbSession, account: RequiredAccount) -> dict[str, Any]:
    """Unblock an account."""
    target = _get_account_or_404(db, account_id)
    forward = get_or_create_relationship(db, account.id, target.id)
    backward = find_relationship(db, target.id, account.id)
    forward.blocking = False
    if backward is not None:
        backward.blocked_by = False
    db.commit()
    return serialize_relationship(db, target.id, forward, source_id=account.id)


@router.post("/api/v1/accounts/{account_id}/mute")
async def mute(account_id: str, request: Request, db: DbSession, account: RequiredAccount) -> dict[str, Any]:
    """Mute an account, optionally with a timed expiry. Accepts form or JSON bodies."""
    from datetime import timedelta

    body = await read_body(request)
    notifications = truthy(body.get("notifications", True))
    duration = int(body.get("duration") or 0)

    target = _get_account_or_404(db, account_id)
    rel = get_or_create_relationship(db, account.id, target.id)
    rel.muting = True
    rel.muting_notifications = notifications
    rel.muting_expires_at = (utcnow() + timedelta(seconds=duration)) if duration else None
    db.commit()
    return serialize_relationship(db, target.id, rel, source_id=account.id)


@router.post("/api/v1/accounts/{account_id}/unmute")
def unmute(account_id: str, db: DbSession, account: RequiredAccount) -> dict[str, Any]:
    """Unmute an account."""
    target = _get_account_or_404(db, account_id)
    rel = get_or_create_relationship(db, account.id, target.id)
    rel.muting = False
    rel.muting_expires_at = None
    db.commit()
    return serialize_relationship(db, target.id, rel, source_id=account.id)


@router.post("/api/v1/accounts/{account_id}/pin")
@router.post("/api/v1/accounts/{account_id}/endorse")
def endorse(account_id: str, db: DbSession, account: RequiredAccount) -> dict[str, Any]:
    """Endorse (feature) an account on the authed user's profile."""
    target = _get_account_or_404(db, account_id)
    rel = get_or_create_relationship(db, account.id, target.id)
    rel.endorsed = True
    db.commit()
    return serialize_relationship(db, target.id, rel, source_id=account.id)


@router.post("/api/v1/accounts/{account_id}/unpin")
@router.post("/api/v1/accounts/{account_id}/unendorse")
def unendorse(account_id: str, db: DbSession, account: RequiredAccount) -> dict[str, Any]:
    """Remove an endorsement."""
    target = _get_account_or_404(db, account_id)
    rel = get_or_create_relationship(db, account.id, target.id)
    rel.endorsed = False
    db.commit()
    return serialize_relationship(db, target.id, rel, source_id=account.id)


@router.post("/api/v1/accounts/{account_id}/note")
async def account_note(account_id: str, request: Request, db: DbSession, account: RequiredAccount) -> dict[str, Any]:
    """Set a private note about an account. Accepts form or JSON bodies."""
    body = await read_body(request)
    comment = body.get("comment", "")
    target = _get_account_or_404(db, account_id)
    rel = get_or_create_relationship(db, account.id, target.id)
    rel.note = comment
    db.commit()
    return serialize_relationship(db, target.id, rel, source_id=account.id)


@router.patch("/api/v1/accounts/update_credentials")
async def update_credentials(
    request: Request,
    db: DbSession,
    config: Config,
    account: RequiredAccount,
) -> dict[str, Any]:
    """Update the authed account's profile fields and avatar/header."""
    form = await read_body(request)

    def get_value(name: str) -> Any:
        source = form.get("source")
        if name.startswith("source[") and isinstance(source, dict):
            return source.get(name[7:-1])
        return form.get(name)

    if (v := get_value("display_name")) is not None:
        if len(str(v)) > 40:
            raise HTTPException(422, "Display name exceeds 40 characters")
        account.display_name = str(v)
    if (v := get_value("note")) is not None:
        if len(str(v)) > 500:
            raise HTTPException(422, "Note exceeds 500 characters")
        account.note = str(v)
    for name in ("avatar_description", "header_description"):
        if name in form:
            value = form[name]
            if value is not None and len(str(value)) > 150:
                raise HTTPException(status_code=422, detail=f"{name} is too long (maximum is 150 characters)")
            setattr(account, name, str(value) if value is not None else "")
    for name in ("indexable", "hide_collections"):
        if name in form:
            setattr(account, name, truthy(form[name]))
    if (v := get_value("locked")) is not None:
        account.locked = str(v).lower() in ("true", "1", "on")
    if (v := get_value("bot")) is not None:
        account.bot = str(v).lower() in ("true", "1", "on")
    if (v := get_value("discoverable")) is not None:
        account.discoverable = str(v).lower() in ("true", "1", "on")
    if (v := get_value("source[privacy]")) is not None:
        account.default_privacy = str(v)
    if (v := get_value("source[sensitive]")) is not None:
        account.default_sensitive = str(v).lower() in ("true", "1", "on")
    if (v := get_value("source[language]")) is not None:
        account.default_language = str(v)

    fields = _collect_fields(form)
    if fields is not None:
        if len(fields) > 4 or any(len(f["value"]) > 255 or len(f["name"]) > 255 for f in fields):
            raise HTTPException(422, "Profile fields exceed instance limits")
        account.fields = fields

    await _store_upload(request, form.get("avatar"), account, "avatar")
    await _store_upload(request, form.get("header"), account, "header")

    db.commit()
    return serialize_account(db, account, config, with_source=True)


@router.get("/api/v1/profile")
def get_profile(db: DbSession, config: Config, account: RequiredAccount) -> dict[str, Any]:
    """Fetch the authed account's own profile (same shape as ``update_credentials``).

    The 4.6 Profile entity additionally requires a few flat editable fields the
    CredentialAccount shape doesn't carry; overlay static defaults for those.
    """
    data = serialize_account(db, account, config, with_source=True)
    data.update(
        {
            "avatar_description": account.avatar_description,
            "header_description": account.header_description,
            "show_featured": True,
            "show_media": True,
            "show_media_replies": True,
        }
    )
    return data


@router.patch("/api/v1/profile")
async def patch_profile(
    request: Request,
    db: DbSession,
    config: Config,
    account: RequiredAccount,
) -> dict[str, Any]:
    """Update the authed account's profile. Newer alias of ``update_credentials``."""
    return await update_credentials(request, db, config, account)


@router.delete("/api/v1/profile/avatar")
def delete_avatar(db: DbSession, config: Config, account: RequiredAccount) -> dict[str, Any]:
    """Clear the authed account's avatar."""
    account.avatar_url = None
    account.avatar_description = ""
    db.commit()
    return serialize_account(db, account, config, with_source=True)


@router.delete("/api/v1/profile/header")
def delete_header(db: DbSession, config: Config, account: RequiredAccount) -> dict[str, Any]:
    """Clear the authed account's header."""
    account.header_url = None
    account.header_description = ""
    db.commit()
    return serialize_account(db, account, config, with_source=True)


# --- helpers ---


def _search_accounts(
    db: DbSession,
    config: Config,
    q: str,
    limit: int,
    offset: int,
    following: bool,
    viewer: Account | None,
) -> list[dict[str, Any]]:
    """Shared substring account search."""
    term = q.lstrip("@").strip()
    like = f"%{term}%"
    query = select(Account).where(
        or_(
            Account.username.ilike(like),
            Account.display_name.ilike(like),
        )
    )
    if following and viewer is not None:
        query = query.where(
            Account.id.in_(
                select(Relationship.target_account_id).where(
                    Relationship.source_account_id == viewer.id, Relationship.following.is_(True)
                )
            )
        )
    query = query.order_by(Account.id).offset(clamp_offset(offset)).limit(clamp_limit(limit, maximum=80))
    from mastodon_mock.moderation import account_is_discoverable

    return [
        serialize_account(db, candidate, config)
        for candidate in db.scalars(query).all()
        if account_is_discoverable(db, candidate, config, viewer)
    ]


def _collect_fields(form: Any) -> list[dict[str, Any]] | None:
    """Collect ``fields_attributes[n][name|value]`` form keys, if present."""
    indices: dict[int, dict[str, str]] = {}
    found = False
    nested = form.get("fields_attributes")
    if isinstance(nested, dict):
        for key, value in nested.items():
            if str(key).isdigit() and isinstance(value, dict):
                indices[int(key)] = {field: str(value.get(field) or "") for field in ("name", "value")}
        found = True
    for key in form:
        if key.startswith("fields_attributes["):
            found = True
            inner = key[len("fields_attributes[") :]
            idx_str, _, rest = inner.partition("]")
            field = rest.strip("[]")
            try:
                idx = int(idx_str)
            except ValueError:
                continue
            indices.setdefault(idx, {})[field] = str(form.get(key))
    if not found:
        return None
    out = []
    for idx in sorted(indices):
        entry = indices[idx]
        out.append({"name": entry.get("name", ""), "value": entry.get("value", ""), "verified_at": None})
    return out


async def _store_upload(request: Request, upload: Any, account: Account, kind: str) -> None:
    """Persist an uploaded avatar/header and set the corresponding URL."""
    if not isinstance(upload, UploadFile):
        return
    import uuid
    from pathlib import Path

    media_dir = Path(request.app.state.media_path) / "profile"
    media_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(upload.filename or "").suffix or ".png"
    name = f"{kind}_{account.id}_{uuid.uuid4().hex}{ext}"
    dest = media_dir / name
    try:
        dest.write_bytes(await upload.read())
    finally:
        await upload.close()
    base = f"{request.url.scheme}://{request.url.netloc}"
    url = f"{base}/media/profile/{name}"
    if kind == "avatar":
        account.avatar_url = url
    else:
        account.header_url = url
