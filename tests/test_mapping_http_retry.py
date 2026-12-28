"""Read-only acquisition retries transient failures without replaying permanent errors."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
import requests

from modules.tools import mapping_http_retry as retry
from modules.tools.authentication import AuthenticatedRequestError


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr(retry.asyncio, "sleep", sleep)
    return sleep


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
async def test_transient_response_recovers(status, no_wait):
    fetch = AsyncMock(side_effect=[{"status": status}, {"status": status}, {"status": 200, "body": "ok"}])
    result = await retry.mapping_get_with_retry(fetch)
    assert result == {"status": 200, "body": "ok", "acquisition_attempts": 3}
    assert [call.args[0] for call in no_wait.await_args_list] == [0.5, 1.0]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 301, 400, 401, 403, 404, 501])
async def test_other_responses_are_not_replayed(status, no_wait):
    fetch = AsyncMock(return_value={"status_code": status})
    assert (await retry.mapping_get_with_retry(fetch))["acquisition_attempts"] == 1
    fetch.assert_awaited_once()
    no_wait.assert_not_awaited()


@pytest.mark.asyncio
async def test_exhausted_response_is_retained():
    fetch = AsyncMock(return_value={"status": 503, "body": "unavailable"})
    result = await retry.mapping_get_with_retry(fetch)
    assert result == {"status": 503, "body": "unavailable", "acquisition_attempts": 3}
    assert fetch.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("secret"),
        httpx.ReadTimeout("secret"),
        httpx.RemoteProtocolError("secret"),
        requests.ConnectionError("secret"),
        requests.Timeout("secret"),
        requests.exceptions.ChunkedEncodingError("secret"),
    ],
)
async def test_transport_recovery_and_exhaustion(error):
    fetch = AsyncMock(side_effect=[error, {"status": 200}])
    assert (await retry.mapping_get_with_retry(fetch))["acquisition_attempts"] == 2
    fetch = AsyncMock(side_effect=error)
    with pytest.raises(type(error)) as caught:
        await retry.mapping_get_with_retry(fetch)
    assert caught.value is error
    assert fetch.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        ValueError("invalid"),
        requests.exceptions.SSLError("certificate"),
        AuthenticatedRequestError("AUTH_CONTEXT_REFRESH_REQUIRED", "refresh"),
        AuthenticatedRequestError("AUTH_TRANSPORT_FAILED", "no typed cause"),
        asyncio.CancelledError(),
    ],
)
async def test_permanent_errors_and_cancellation_propagate(error, no_wait):
    fetch = AsyncMock(side_effect=error)
    with pytest.raises(type(error)):
        await retry.mapping_get_with_retry(fetch)
    fetch.assert_awaited_once()
    no_wait.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("cause,retried", [(requests.Timeout(), True), (requests.exceptions.SSLError(), False)])
async def test_sanitized_authenticated_transport_category(cause, retried):
    error = AuthenticatedRequestError("AUTH_TRANSPORT_FAILED", "sanitized")
    error.__cause__ = cause
    fetch = AsyncMock(side_effect=[error, {"status_code": 200}])
    if retried:
        assert (await retry.mapping_get_with_retry(fetch))["acquisition_attempts"] == 2
    else:
        with pytest.raises(AuthenticatedRequestError):
            await retry.mapping_get_with_retry(fetch)
    assert fetch.await_count == (2 if retried else 1)
