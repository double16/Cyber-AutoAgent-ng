"""Bounded retries for read-only mapping acquisition, never assessment comparisons."""

import asyncio
from collections.abc import Awaitable, Callable

import httpx
import requests

_TRANSIENT_STATUSES = {408, 429, 500, 502, 503, 504}


def _transient_transport(error: Exception) -> bool:
    # Authenticated HTTP deliberately wraps transport errors with a sanitized category.
    from modules.tools.authentication import AuthenticatedRequestError

    if isinstance(error, AuthenticatedRequestError):
        return (
            error.category == "AUTH_TRANSPORT_FAILED"
            and isinstance(
                error.__cause__, (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError)
            )
            and not isinstance(error.__cause__, requests.exceptions.SSLError)
        )
    return isinstance(
        error,
        (
            httpx.TimeoutException,
            httpx.NetworkError,
            httpx.RemoteProtocolError,
            requests.ConnectionError,
            requests.Timeout,
            requests.exceptions.ChunkedEncodingError,
        ),
    ) and not isinstance(error, requests.exceptions.SSLError)


async def mapping_get_with_retry(fetch: Callable[[], Awaitable[dict]]) -> dict:
    """Try a GET at most three times with 0.5/1-second backoff.

    Keep the final response or exception. Never log transport text or change authentication.
    Callers must supply only read-only acquisition, never validation/comparison probes.
    """
    for attempt in range(3):
        try:
            response = await fetch()
        except Exception as error:
            if attempt == 2 or not _transient_transport(error):
                raise
        else:
            status = response.get("status_code", response.get("status"))
            if status not in _TRANSIENT_STATUSES or attempt == 2:
                return {**response, "acquisition_attempts": attempt + 1}
        await asyncio.sleep(0.5 * 2**attempt)
    raise AssertionError("Unreachable retry state")  # pragma: no cover
