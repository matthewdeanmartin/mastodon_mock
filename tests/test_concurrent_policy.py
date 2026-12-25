"""Concurrent notification polling and OAuth requests over loopback HTTP."""

from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from threading import Event
from typing import Any

import httpx2 as httpx
from sqlalchemy import Engine, event


def fetch_policy(base_url: str) -> str:
    """Poll the account policy from an independent client process."""
    response = httpx.get(
        f"{base_url}/api/v2/notifications/policy",
        headers={"Authorization": "Bearer alice_token"},
        timeout=20,
    )
    response.raise_for_status()
    return str(response.json()["for_new_accounts"])


def test_revoke_during_policy_poll(live_server: str) -> None:
    """A first policy read can overlap a successful, effective token revocation."""
    counting = Event()
    finish_poll = Event()

    def pause_summary(_conn: Any, _cursor: Any, statement: str, *_unused: Any) -> None:
        # Hold the GET at its real summary query so overlap is deterministic.
        if "count(" in statement and "FROM notification_requests" in statement:
            counting.set()
            assert finish_poll.wait(15)

    event.listen(Engine, "before_cursor_execute", pause_summary)
    try:
        with ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn")) as clients:
            poll = clients.submit(fetch_policy, live_server)
            try:
                assert counting.wait(15)
                revoke = httpx.post(f"{live_server}/oauth/revoke", data={"token": "alice_token"}, timeout=10)
            finally:
                finish_poll.set()
            assert poll.result(timeout=15) == "accept"
            assert revoke.status_code == 200
            post = httpx.post(
                f"{live_server}/api/v1/statuses",
                headers={"Authorization": "Bearer alice_token"},
                json={"status": "revoked"},
            )
            assert post.status_code == 401
    finally:
        event.remove(Engine, "before_cursor_execute", pause_summary)
