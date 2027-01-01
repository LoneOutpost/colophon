"""Shared HTTP concerns for the adapter layer.

`HTTP_RETRY` is the single retry policy every outbound HTTP adapter uses, so
attempt count, backoff, and the retryable-exception set are tuned in one place
rather than drifting across providers.
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from colophon.core.sources import SourceUnavailable

# Retry transient transport errors (DNS, connect, read timeouts) up to 3 attempts
# with exponential backoff; reraise the last error rather than tenacity's wrapper.
HTTP_RETRY = retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(min=0.5, max=4),
    retry=retry_if_exception_type(httpx.TransportError),
    reraise=True,
)


# Client-error statuses that mean "not now" or "not you", not "no such book". Google Books reports an
# exhausted quota as 403.
_REFUSED = frozenset({401, 403, 408, 429})


async def answer_or_none(request: Awaitable[httpx.Response]) -> httpx.Response | None:
    """Await `request` and sort its outcome: a usable response, None when the source answered that it
    has nothing (404 and other client errors), or `SourceUnavailable` when it could not answer
    (transport error, refusal, rate limit, server error)."""
    try:
        resp = await request
    except httpx.HTTPError as exc:
        raise SourceUnavailable(f"{type(exc).__name__}: {exc}") from exc
    if resp.status_code in _REFUSED or resp.status_code >= 500:
        raise SourceUnavailable(f"HTTP {resp.status_code}")
    return None if resp.status_code >= 400 else resp


@HTTP_RETRY
async def _retried_get(
    client: httpx.AsyncClient, path: str, params: dict[str, object]
) -> httpx.Response:
    return await client.get(path, params=params)


async def get_json_list(
    client: httpx.AsyncClient, path: str, *, params: dict[str, object], key: str
) -> list[Any]:
    """GET `path` (with `HTTP_RETRY`) and return `body[key]` as a list.

    Encapsulates the search shape shared by the flat-list source adapters. Raises
    `SourceUnavailable` when the source could not answer (see `answer_or_none`); a 404,
    or a body whose `key` is missing or empty, yields `[]`."""
    resp = await answer_or_none(_retried_get(client, path, params))
    if resp is None:
        return []
    return (resp.json() or {}).get(key) or []
