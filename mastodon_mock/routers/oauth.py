"""Apps & auth endpoints. See docs/overview/how-it-works.md.

Security is faked: tokens are random strings mapped 1:1 to accounts. The
``client_credentials`` grant always succeeds; ``password`` is rejected (matching
current Mastodon). ``authorization_code`` is supported via a bare-bones account
picker at ``/oauth/authorize`` (see "Optional: permissive code flow" in docs/overview/how-it-works.md)
for GUI clients (Whalebird, Fedistar) that do the full browser-redirect login.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import secrets
import time
from dataclasses import dataclass
from html import escape
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote_plus, urlencode

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from mastodon_mock.db.models import Account, OAuthApp, OAuthToken, utcnow
from mastodon_mock.deps import Config, CurrentToken, DbSession, RequiredAccount
from mastodon_mock.routers.helpers import read_body
from mastodon_mock.serializers.accounts import serialize_account
from mastodon_mock.serializers.common import account_acct, sid
from mastodon_mock.serializers.instance import VAPID_PUBLIC_KEY
from mastodon_mock.versioning import api_version_for

if TYPE_CHECKING:
    from mastodon_mock.faults import FaultStore


router = APIRouter(tags=["oauth"])

_DEFAULT_SCOPES = ["read", "write", "follow", "push"]


@dataclass(frozen=True)
class SignupGrant:
    """A short-lived signup code bound to the application that requested it."""

    username: str
    client_id: str
    redirect_uri: str
    scopes: list[str]
    challenge: str
    expires: float


def _token() -> str:
    """Generate a random opaque token."""
    return secrets.token_urlsafe(32)


_AUTHORIZE_CODE_PREFIX = "mockcode_"


def _encode_authorize_code(username: str) -> str:
    """Build an opaque authorization code that round-trips the chosen username.

    There's no server-side "pending authorization" table, so the code is
    self-describing (mock-only shortcut — see docs/overview/how-it-works.md's "Optional: permissive
    code flow" section).
    """
    return f"{_AUTHORIZE_CODE_PREFIX}{username}"


def _decode_authorize_code(code: str) -> str | None:
    """Recover the username from a code minted by ``_encode_authorize_code``."""
    if not code.startswith(_AUTHORIZE_CODE_PREFIX):
        return None
    return code[len(_AUTHORIZE_CODE_PREFIX) :] or None


@router.post("/api/v1/apps")
async def create_app(request: Request, db: DbSession, config: Config) -> dict[str, Any]:
    """Register an OAuth application.

    Accepts form or JSON bodies (see ``read_body``) — some clients (e.g. Whalebird)
    POST this as JSON rather than the form-encoded body Mastodon.py sends, and
    ``redirect_uris``/``scopes`` may arrive as either a string or a JSON array.
    """
    body = await read_body(request)
    client_name = body.get("client_name")
    if not client_name:
        raise HTTPException(status_code=422, detail="Validation failed: Client name can't be blank")
    redirect_uris = body.get("redirect_uris", "urn:ietf:wg:oauth:2.0:oob")
    scopes = body.get("scopes", "read")
    website = body.get("website")

    app = OAuthApp(
        client_id=_token(),
        client_secret=_token(),
        name=client_name,
        website=website,
        redirect_uris=redirect_uris if isinstance(redirect_uris, list) else str(redirect_uris).split("\n"),
        scopes=scopes if isinstance(scopes, list) else str(scopes).split(" "),
    )
    db.add(app)
    db.commit()
    return {
        "id": sid(app.id),
        "name": app.name,
        "website": app.website,
        "redirect_uri": "\n".join(app.redirect_uris),
        "redirect_uris": app.redirect_uris,
        "client_id": app.client_id,
        "client_secret": app.client_secret,
        "client_secret_expires_at": 0,  # nosec B105 - zero means no expiry
        **({"vapid_key": VAPID_PUBLIC_KEY} if api_version_for(config.mocked_version) < 12 else {}),
        "scopes": app.scopes,
    }


@router.post("/oauth/token")
async def oauth_token(request: Request, db: DbSession) -> dict[str, Any]:
    """Issue tokens. Only ``client_credentials``, ``authorization_code``, and ``refresh_token`` succeed."""
    form = await read_body(request)
    grant_type = form.get("grant_type")

    if grant_type == "client_credentials":
        app = _resolve_app(db, form.get("client_id"))
        token = OAuthToken(
            access_token=_token(),
            app_id=app.id if app else None,
            account_id=None,
            scopes=str(form.get("scope", "read")).split(" "),
            created_at=utcnow(),
        )
        db.add(token)
        db.commit()
        return _token_response(token)

    if grant_type == "refresh_token":
        existing = db.query(OAuthToken).filter(OAuthToken.refresh_token == form.get("refresh_token")).first()
        if existing is None:
            raise HTTPException(status_code=400, detail="invalid_grant")
        existing.access_token = _token()
        db.commit()
        return _token_response(existing)

    if grant_type == "authorization_code":
        code = str(form.get("code", ""))
        username: str | None
        signup: SignupGrant | None = request.app.state.signup_codes.get(code)
        if signup is not None:
            client_id = str(form.get("client_id", ""))
            secret = str(form.get("client_secret", ""))
            scheme, _, value = request.headers.get("Authorization", "").partition(" ")
            if scheme.lower() == "basic":
                try:
                    credentials = base64.b64decode(value, validate=True).decode("utf-8")
                    client_id, _, secret = map(unquote_plus, credentials.partition(":"))
                except (ValueError, binascii.Error):
                    raise HTTPException(401, "invalid_client") from None
            client = _resolve_app(db, client_id)
            if client is None or not secrets.compare_digest(client.client_secret.encode(), secret.encode()):
                raise HTTPException(401, "invalid_client")
            if (
                signup.expires < time.monotonic()
                or client_id != signup.client_id
                or signup.redirect_uri != form.get("redirect_uri")
            ):
                raise HTTPException(400, "invalid_grant")
            if signup.challenge:
                verifier = str(form.get("code_verifier", ""))
                digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
                if not secrets.compare_digest(signup.challenge, digest):
                    raise HTTPException(400, "invalid_grant")
            del request.app.state.signup_codes[code]
            username = signup.username
        else:
            username = _decode_authorize_code(code)
        account = db.query(Account).filter(Account.username == username, Account.domain.is_(None)).first()
        if username is None or account is None:
            raise HTTPException(status_code=400, detail="invalid_grant")
        from mastodon_mock.moderation import account_is_active

        if not account_is_active(account) and not (
            signup
            and not account.approved
            and not account.disabled
            and not account.suspended
            and account.requested_deletion_at is None
        ):
            raise HTTPException(status_code=403, detail="Your login is currently disabled")
        app = _resolve_app(db, signup.client_id if signup else form.get("client_id"))
        token = OAuthToken(
            access_token=_token(),
            app_id=app.id if app else None,
            account_id=account.id,
            scopes=signup.scopes if signup else (app.scopes if app else list(_DEFAULT_SCOPES)),
            created_at=utcnow(),
        )
        db.add(token)
        db.commit()
        return _token_response(token)

    raise HTTPException(status_code=400, detail="unsupported_grant_type")


@router.get("/oauth/authorize")
def oauth_authorize_picker(
    request: Request,
    db: DbSession,
    client_id: str,
    redirect_uri: str,
    response_type: str,
    scope: str = "read",
    state: str = "",
    prompt: str = "",
    code_challenge: str = "",
    code_challenge_method: str = "",
) -> Response:
    """Render a bare-bones account picker for the authorization-code flow.

    Real clients with a browser-redirect login (Whalebird, Fedistar) hit this with
    ``response_type=code``. There's no session/login concept in the mock, so instead
    of guessing an account, this renders a tiny HTML page listing local accounts;
    picking one POSTs back here and issues the redirect with a code.
    """
    accounts = db.query(Account).filter(Account.domain.is_(None)).order_by(Account.id).all()

    options = "\n".join(
        f'<li><button type="submit" name="username" value="{escape(a.username)}">'
        f"{escape(a.display_name or a.username)} (@{escape(a.username)})</button></li>"
        for a in accounts
    )
    creating = prompt == "create" and api_version_for(request.app.state.config.mocked_version) >= 12
    if creating:
        if response_type != "code":
            raise HTTPException(400, "unsupported_response_type")
        validate_signup(request, db, client_id, redirect_uri, scope, code_challenge, code_challenge_method)
        controls = (
            '<input type="hidden" name="prompt" value="create">'
            f'<input type="hidden" name="code_challenge" value="{escape(code_challenge)}">'
            f'<input type="hidden" name="code_challenge_method" value="{escape(code_challenge_method)}">'
            '<label>New local username <input name="username" required></label>'
            '<label>Email <input name="email" type="email" required></label>'
            '<button type="submit">Create account</button>'
        )
    else:
        controls = f"<ul>{options}</ul>"
    html = f"""<!doctype html>
<html><head><title>mastodon_mock: choose an account</title></head>
<body>
<h1>mastodon_mock</h1>
<p>Authorize this app as:</p>
<form method="post" action="/oauth/authorize">
  <input type="hidden" name="redirect_uri" value="{escape(redirect_uri)}">
  <input type="hidden" name="client_id" value="{escape(client_id)}">
  <input type="hidden" name="scope" value="{escape(scope)}">
  <input type="hidden" name="state" value="{escape(state)}">
  {controls}
</form>
</body></html>"""
    return Response(content=html, media_type="text/html")


def validate_signup(
    request: Request, db: DbSession, client_id: str, redirect_uri: str, scope: str, challenge: str, method: str
) -> None:
    """Only accept new accounts for a registered application and callback."""
    config = request.app.state.config
    if api_version_for(config.mocked_version) < 12 or not config.registrations_enabled:
        raise HTTPException(403, "Registrations are closed")
    app = _resolve_app(db, client_id)
    if app is None or redirect_uri not in app.redirect_uris:
        raise HTTPException(400, "Invalid client or redirect URI")
    if any(item not in app.scopes and item.split(":")[0] not in app.scopes for item in scope.split()):
        raise HTTPException(400, "invalid_scope")
    if (challenge or method) and (method != "S256" or not re.fullmatch(r"[A-Za-z0-9_-]{43}", challenge)):
        raise HTTPException(400, "Invalid PKCE challenge")


@router.post("/oauth/authorize")
async def oauth_authorize_submit(request: Request, db: DbSession) -> Response:
    """Issue a code for the chosen account and redirect (or display it for ``oob``)."""
    form = await request.form()
    username = str(form.get("username", ""))
    redirect_uri = str(form.get("redirect_uri") or "urn:ietf:wg:oauth:2.0:oob")
    state = str(form.get("state", ""))
    if form.get("prompt") == "create":
        from mastodon_mock.moderation import signup_block_reason

        client_id = str(form.get("client_id", ""))
        scope = str(form.get("scope", "read"))
        challenge = str(form.get("code_challenge", ""))
        validate_signup(
            request, db, client_id, redirect_uri, scope, challenge, str(form.get("code_challenge_method", ""))
        )
        email = str(form.get("email", "")).strip()
        if not re.fullmatch(r"[A-Za-z0-9_]{1,30}", username) or "@" not in email:
            raise HTTPException(422, "A local username and email are required")
        blocked = signup_block_reason(db, email, request.client.host if request.client else None)
        if blocked:
            raise HTTPException(422, blocked)
        if db.query(Account).filter(func.lower(Account.username) == username.lower(), Account.domain.is_(None)).first():
            raise HTTPException(422, "Username already taken")
        db.add(
            Account(
                username=username,
                display_name=username,
                email=email,
                approved=not request.app.state.config.registration_approval_required,
            )
        )
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(422, "Username already taken") from exc
        code = secrets.token_urlsafe(32)
        codes = request.app.state.signup_codes
        if len(codes) >= 1024:
            del codes[next(iter(codes))]
        codes[code] = SignupGrant(username, client_id, redirect_uri, scope.split(), challenge, time.monotonic() + 600)
    else:
        code = _encode_authorize_code(username)

    if redirect_uri == "urn:ietf:wg:oauth:2.0:oob":
        return Response(
            content=f"<!doctype html><html><body><p>Authorization code: {code}</p></body></html>",
            media_type="text/html",
        )

    separator = "&" if "?" in redirect_uri else "?"
    params = {"code": code}
    if state:
        params["state"] = state
    target = redirect_uri + separator + urlencode(params)
    return RedirectResponse(url=target, status_code=302)


@router.post("/oauth/revoke")
async def oauth_revoke(request: Request, db: DbSession) -> dict[str, Any]:
    """Revoke (delete) a token."""
    form = await request.form()
    token_value = form.get("token")
    if token_value:
        existing = db.query(OAuthToken).filter(OAuthToken.access_token == token_value).first()
        if existing is not None:
            db.delete(existing)
            db.commit()
    return {}


@router.get("/.well-known/oauth-authorization-server")
def oauth_server_info(request: Request) -> dict[str, Any]:
    """Advertise the OAuth server config (no password grant; matches 4.4+)."""
    base = f"{request.url.scheme}://{request.url.netloc}"
    return {
        "issuer": f"{base}/",
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "revocation_endpoint": f"{base}/oauth/revoke",
        "userinfo_endpoint": f"{base}/oauth/userinfo",
        "app_registration_endpoint": f"{base}/api/v1/apps",
        "service_documentation": "https://docs.joinmastodon.org/",
        "scopes_supported": [*_DEFAULT_SCOPES, "profile", "read:collections", "write:collections"],
        **(
            {"prompt_values_supported": ["login", "create"]}
            if api_version_for(request.app.state.config.mocked_version) >= 12
            else {}
        ),
        "response_types_supported": ["code"],
        "response_modes_supported": ["query", "fragment", "form_post"],
        "grant_types_supported": ["authorization_code", "client_credentials"],
        "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
        "code_challenge_methods_supported": ["S256"],
    }


@router.get("/oauth/userinfo")
def oauth_userinfo(account: RequiredAccount, config: Config) -> dict[str, Any]:
    """Minimal OIDC-ish claims derived from the authed account."""
    acct = account_acct(account.username, account.domain)
    return {
        "sub": sid(account.id),
        "preferred_username": account.username,
        "name": account.display_name,
        "profile": f"{config.base_url}/@{acct}",
    }


@router.get("/api/v1/apps/verify_credentials")
def app_verify_credentials(db: DbSession, token: CurrentToken, config: Config) -> dict[str, Any]:
    """Return info about the app for the bearer token."""
    if token is None or token.app_id is None:
        raise HTTPException(status_code=401, detail="The access token is invalid")
    app = db.get(OAuthApp, token.app_id)
    if app is None:
        raise HTTPException(status_code=401, detail="The access token is invalid")
    return {
        "id": sid(app.id),
        "redirect_uris": app.redirect_uris,
        "redirect_uri": "\n".join(app.redirect_uris),
        "name": app.name,
        "website": app.website,
        "scopes": app.scopes,
        **({"vapid_key": VAPID_PUBLIC_KEY} if api_version_for(config.mocked_version) < 12 else {}),
    }


@router.post("/api/v1/accounts", status_code=200)
async def create_account(request: Request, db: DbSession, token: CurrentToken) -> dict[str, Any]:
    """Self-service signup: create an account + user token."""
    form = await request.form()
    username = form.get("username")
    email = form.get("email")
    password = form.get("password")
    agreement = str(form.get("agreement", "")).lower() in ("true", "1", "on")

    if not username or not email or not password:
        raise HTTPException(status_code=422, detail="Validation failed")
    if not agreement:
        raise HTTPException(status_code=422, detail="agreement must be accepted")
    from mastodon_mock.moderation import signup_block_reason

    blocked = signup_block_reason(db, str(email), request.client.host if request.client else None)
    if blocked is not None:
        raise HTTPException(status_code=422, detail=blocked)

    existing = db.query(Account).filter(Account.username == username, Account.domain.is_(None)).first()
    if existing is not None:
        raise HTTPException(
            status_code=422, detail={"error": "Validation failed", "details": {"username": [{"error": "ERR_TAKEN"}]}}
        )

    account = Account(username=username, display_name=username, created_at=utcnow(), fields=[])
    db.add(account)
    db.flush()
    new_token = OAuthToken(
        access_token=_token(),
        app_id=token.app_id if token else None,
        account_id=account.id,
        scopes=list(_DEFAULT_SCOPES),
        created_at=utcnow(),
    )
    db.add(new_token)
    db.commit()
    return _token_response(new_token)


@router.post("/api/v1/emails/confirmations", status_code=200)
def email_resend_confirmation() -> dict[str, Any]:
    """Stub: accept and do nothing."""
    return {}


@router.post("/api/v1/_mock/login")
async def mock_login(request: Request, db: DbSession) -> dict[str, Any]:
    """Mock-only shortcut: issue a user token for a username."""
    body = await request.json()
    username = body.get("username")
    account = db.query(Account).filter(Account.username == username, Account.domain.is_(None)).first()
    if account is None:
        raise HTTPException(status_code=404, detail="Unknown account")
    from mastodon_mock.moderation import account_is_active

    if not account_is_active(account):
        raise HTTPException(status_code=403, detail="Your login is currently disabled")
    token = OAuthToken(
        access_token=_token(),
        account_id=account.id,
        scopes=list(_DEFAULT_SCOPES),
        created_at=utcnow(),
    )
    db.add(token)
    db.commit()
    return _token_response(token)


@router.post("/api/v1/_mock/dev_user", status_code=200)
async def mock_create_dev_user(request: Request, db: DbSession) -> dict[str, Any]:
    """Mock-only: create a fresh local account (+ token) for the dev login UI.

    Body (all optional): ``{"username": str, "display_name": str, "admin": bool}``.
    When ``username`` is omitted a unique one is generated. ``admin`` sets the account
    ``role`` to ``admin`` (the mock does not enforce roles, but the admin panel uses it
    to decide what to show).
    """
    try:
        body = await request.json()
    except Exception:
        body = {}

    admin = bool(body.get("admin"))
    prefix = "admin" if admin else "user"
    username = (body.get("username") or "").strip() or f"{prefix}_{secrets.token_hex(3)}"

    existing = db.query(Account).filter(Account.username == username, Account.domain.is_(None)).first()
    if existing is not None:
        raise HTTPException(status_code=422, detail=f"Username {username!r} already taken")

    account = Account(
        username=username,
        display_name=(body.get("display_name") or "").strip() or username,
        created_at=utcnow(),
        fields=[],
        email=f"{username}@local",
        role="admin" if admin else "user",
    )
    db.add(account)
    db.flush()
    token = OAuthToken(
        access_token=_token(),
        account_id=account.id,
        scopes=list(_DEFAULT_SCOPES),
        created_at=utcnow(),
    )
    db.add(token)
    db.commit()
    return {
        "id": sid(account.id),
        "username": account.username,
        "display_name": account.display_name,
        "role": account.role,
        "access_token": token.access_token,
    }


@router.get("/api/v1/_mock/dev_users")
def mock_list_dev_users(db: DbSession) -> list[dict[str, Any]]:
    """Mock-only: list local accounts that have a usable token, for the dev login UI.

    Returns the most-recent token per account so a tester can click to autofill it.
    """
    rows = (
        db.query(Account, OAuthToken)
        .join(OAuthToken, OAuthToken.account_id == Account.id)
        .filter(Account.domain.is_(None))
        .order_by(OAuthToken.created_at.desc())
        .all()
    )
    seen: set[int] = set()
    out: list[dict[str, Any]] = []
    for account, token in rows:
        if account.id in seen:
            continue
        seen.add(account.id)
        out.append(
            {
                "id": sid(account.id),
                "username": account.username,
                "display_name": account.display_name,
                "role": account.role,
                "access_token": token.access_token,
            }
        )
    return out


@router.post("/api/v1/_mock/reset", status_code=200)
def mock_reset(request: Request) -> dict[str, Any]:
    """Mock-only: drop+recreate all tables and re-apply seed data."""
    from mastodon_mock.db.base import Base
    from mastodon_mock.db.seed import apply_seed_data

    engine = request.app.state.engine
    config = request.app.state.config
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    apply_seed_data(engine, config.seed)
    store = getattr(request.app.state, "fault_store", None)
    if store is not None:
        store.clear()
    return {"ok": True}


# Server-side caps so a browser can't request a "large"/"huge" cohort that wedges the
# single shared SQLite connection. The "medium" preset (~300k rows, ~3s) is allowed; the
# CLI is uncapped. See docs/usage/data-generation.md.
_SAMPLE_MAX_ACCOUNTS = 2000
_SAMPLE_MAX_ROWS = 750_000


@router.post("/api/v1/_mock/sample_data", status_code=200)
async def mock_sample_data(request: Request) -> dict[str, Any]:
    """Mock-only: bulk-generate a throwaway sample cohort into the running DB.

    Body (all optional): a ``preset`` name and/or individual ``SampleDataConfig``
    fields, merged over the server's configured default profile. Capped so a browser
    can't request a runaway shape.
    """
    from mastodon_mock.config import PRESETS, SampleDataConfig
    from mastodon_mock.db.sample_data import estimate_rows, generate_sample_data

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}

    config = request.app.state.config
    base = config.sample_data
    preset = body.get("preset")
    if preset is not None:
        if preset not in PRESETS:
            raise HTTPException(status_code=422, detail=f"Unknown preset {preset!r}")
        base = PRESETS[preset]

    data = base.model_dump()
    fields = set(SampleDataConfig.model_fields)
    data.update({k: v for k, v in body.items() if k in fields})
    cfg = SampleDataConfig.model_validate(data)

    if cfg.accounts > _SAMPLE_MAX_ACCOUNTS or estimate_rows(cfg) > _SAMPLE_MAX_ROWS:
        raise HTTPException(
            status_code=422,
            detail=f"Shape too large for the browser endpoint (max {_SAMPLE_MAX_ACCOUNTS} accounts / "
            f"~{_SAMPLE_MAX_ROWS:,} rows). Use the gen-data CLI for larger cohorts.",
        )

    report = generate_sample_data(request.app.state.engine, cfg)
    return {"report": report.to_dict()}


@router.post("/api/v1/_mock/faults", status_code=200)
async def mock_add_fault(request: Request) -> dict[str, Any]:
    """Mock-only: register a fault-injection rule. See docs/usage/writing-tests.md."""
    store: FaultStore | None = getattr(request.app.state, "fault_store", None)
    if store is None:
        raise HTTPException(status_code=404, detail="Fault injection is not enabled")
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="Rule body must be an object")
    try:
        rule = store.add(body)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return rule.to_dict()


@router.get("/api/v1/_mock/faults")
def mock_list_faults(request: Request) -> list[dict[str, Any]]:
    """Mock-only: list active fault rules with their remaining budgets."""
    store: FaultStore | None = getattr(request.app.state, "fault_store", None)
    if store is None:
        raise HTTPException(status_code=404, detail="Fault injection is not enabled")
    return [rule.to_dict() for rule in store.list()]


@router.delete("/api/v1/_mock/faults/{rule_id}", status_code=200)
def mock_delete_fault(rule_id: str, request: Request) -> dict[str, Any]:
    """Mock-only: remove one fault rule by id."""
    store = getattr(request.app.state, "fault_store", None)
    if store is None:
        raise HTTPException(status_code=404, detail="Fault injection is not enabled")
    removed = store.remove(rule_id)
    if not removed:
        raise HTTPException(status_code=404, detail=f"No fault rule {rule_id!r}")
    return {"ok": True}


@router.delete("/api/v1/_mock/faults", status_code=200)
def mock_clear_faults(request: Request) -> dict[str, Any]:
    """Mock-only: clear all fault rules."""
    store = getattr(request.app.state, "fault_store", None)
    if store is None:
        raise HTTPException(status_code=404, detail="Fault injection is not enabled")
    store.clear()
    return {"ok": True}


def _resolve_app(db: DbSession, client_id: Any) -> OAuthApp | None:
    """Look up an app by client_id, if provided."""
    if not client_id:
        return None
    return db.query(OAuthApp).filter(OAuthApp.client_id == client_id).first()


def _token_response(token: OAuthToken) -> dict[str, Any]:
    """Shape an oauth token response."""
    return {
        "access_token": token.access_token,
        # "Bearer" is the OAuth token_type label, not a secret.
        "token_type": "Bearer",  # nosec B105
        "scope": " ".join(token.scopes),
        "created_at": int(token.created_at.timestamp()),
    }


def serialize_authed_account(db: DbSession, account: Account, config: Config) -> dict[str, Any]:
    """Convenience used by tests/other routers (kept here for cohesion)."""
    return serialize_account(db, account, config, with_source=True)
