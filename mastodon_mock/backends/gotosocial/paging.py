"""Exclusive ULID cursor windows and navigation links for GoToSocial."""

from __future__ import annotations

from collections.abc import Iterable
from itertools import islice
from typing import Any, TypeVar
from urllib.parse import urlencode

from fastapi import Request, Response

from .protocol import fail

__all__ = ["paginate"]

Item = TypeVar("Item")


def paginate(
    request: Request, response: Response, items: Iterable[tuple[str, Item]], filters: dict[str, Any], maximum: int = 40
) -> list[Item]:
    """Take a filtered, newest-first stream. A min_id requests the nearest newer rows."""
    from collections import deque

    params = request.query_params
    try:
        limit = min(maximum, max(1, int(params.get("limit") or 20) or 20))
    except ValueError:
        fail(400, "bad integer limit value")
    newer = params.get("min_id", "")
    lower = newer or params.get("since_id", "")
    upper = params.get("max_id", "")
    window = ((key, item) for key, item in items if key > lower and (not upper or key < upper))
    page = list(deque(window, maxlen=limit)) if newer else list(islice(window, limit))
    if page:
        base = request.app.state.config.origin + request.url.path
        links = []
        for rel, key, entry in (("next", "max_id", page[-1]), ("prev", "min_id", page[0])):
            query = urlencode({"limit": limit, **filters, key: entry[0]}, doseq=True)
            links.append(f'<{base}?{query}>; rel="{rel}"')
        response.headers["Link"] = ", ".join(links)
    return [item for _, item in page]
