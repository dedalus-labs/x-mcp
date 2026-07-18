from __future__ import annotations

from pathlib import Path
import sys
from typing import Any, ClassVar

from typing_extensions import Self

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import x


class FakeResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = "not-json"

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeAsyncClient:
    calls: ClassVar[list[dict[str, Any]]] = []
    response = FakeResponse({"data": [{"id": "1", "text": "hello"}]})

    def __init__(self, timeout: float) -> None:
        self.timeout = timeout

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def get(self, url: str, headers: dict[str, str], params: dict[str, Any]) -> FakeResponse:
        self.calls.append({"url": url, "headers": headers, "params": params, "timeout": self.timeout})
        return self.response


class EmptySuccessResponse:
    success = True
    response = None
    error = None


class EmptySuccessContext:
    async def dispatch(self, _connection: str, _request: object) -> EmptySuccessResponse:
        return EmptySuccessResponse()


@pytest.fixture(autouse=True)
def reset_fake_client(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeAsyncClient.calls = []
    FakeAsyncClient.response = FakeResponse({"data": [{"id": "1", "text": "hello"}]})
    monkeypatch.setattr(x.httpx, "AsyncClient", FakeAsyncClient)


@pytest.mark.asyncio
async def test_hermes_search_uses_xquik_api_key_header(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("X_MCP_READ_BACKEND", "hermes")
    monkeypatch.setenv("XQUIK_API_KEY", "xq_test")
    monkeypatch.setenv("HERMES_TWEET_TIMEOUT", "12")

    result = await x.x_search_recent("ai agents", max_results=25)

    assert result.success is True
    assert FakeAsyncClient.calls == [
        {
            "url": "https://xquik.com/api/v1/x/tweets/search",
            "headers": {"x-api-key": "xq_test"},
            "params": {"q": "ai agents", "limit": 25, "queryType": "Latest"},
            "timeout": 12.0,
        }
    ]


@pytest.mark.asyncio
async def test_hermes_tweet_lookup_uses_bearer_header(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("X_MCP_READ_BACKEND", "xquik")
    monkeypatch.setenv("HERMES_TWEET_API_KEY", "token")
    monkeypatch.setenv("HERMES_TWEET_BASE_URL", "https://example.test/")

    result = await x.x_get_tweet("123")

    assert result.success is True
    assert FakeAsyncClient.calls[0]["url"] == "https://example.test/api/v1/x/tweets/123"
    assert FakeAsyncClient.calls[0]["headers"] == {"Authorization": "Bearer token"}


@pytest.mark.asyncio
async def test_hermes_backend_reports_unsupported_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("X_MCP_READ_BACKEND", "hermes")
    monkeypatch.setenv("XQUIK_API_KEY", "xq_test")

    result = await x.x_get_list("42")

    assert result.success is False
    assert result.error == "Hermes Tweet backend does not support /lists/42."
    assert FakeAsyncClient.calls == []


@pytest.mark.asyncio
async def test_hermes_backend_maps_user_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("X_MCP_READ_BACKEND", "hermes")
    monkeypatch.setenv("XQUIK_API_KEY", "xq_test")

    await x.x_get_user("123")
    await x.x_get_user_by_username("alice")
    await x.x_get_users(["123", "456"])

    assert [call["url"] for call in FakeAsyncClient.calls] == [
        "https://xquik.com/api/v1/x/users/123",
        "https://xquik.com/api/v1/x/users/alice",
        "https://xquik.com/api/v1/x/users/batch",
    ]
    assert FakeAsyncClient.calls[2]["params"] == {"ids": "123,456"}


@pytest.mark.asyncio
async def test_hermes_backend_maps_timeline_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("X_MCP_READ_BACKEND", "hermes")
    monkeypatch.setenv("XQUIK_API_KEY", "xq_test")

    await x.x_get_user_tweets("123")
    await x.x_get_user_mentions("123")
    await x.x_get_followers("123", max_results=50)
    await x.x_get_following("123", max_results=1000)

    assert [call["url"] for call in FakeAsyncClient.calls] == [
        "https://xquik.com/api/v1/x/users/123/tweets",
        "https://xquik.com/api/v1/x/users/123/mentions",
        "https://xquik.com/api/v1/x/users/123/followers",
        "https://xquik.com/api/v1/x/users/123/following",
    ]
    assert FakeAsyncClient.calls[0]["params"] == {"pageSize": 10}
    assert FakeAsyncClient.calls[1]["params"] == {"pageSize": 10}
    assert FakeAsyncClient.calls[2]["params"] == {"pageSize": 50}
    assert FakeAsyncClient.calls[3]["params"] == {"pageSize": 200}


@pytest.mark.asyncio
async def test_hermes_backend_maps_batch_tweet_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("X_MCP_READ_BACKEND", "hermes")
    monkeypatch.setenv("XQUIK_API_KEY", "xq_test")

    result = await x.x_get_tweets(["123", "456"])

    assert result.success is True
    assert FakeAsyncClient.calls[0]["url"] == "https://xquik.com/api/v1/x/tweets"
    assert FakeAsyncClient.calls[0]["params"] == {"ids": "123,456"}


@pytest.mark.asyncio
async def test_hermes_backend_reports_http_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("X_MCP_READ_BACKEND", "hermes")
    monkeypatch.setenv("XQUIK_API_KEY", "xq_test")
    FakeAsyncClient.response = FakeResponse({"error": "insufficient credits"}, status_code=402)

    result = await x.x_get_tweet("123")

    assert result.success is False
    assert result.data == {"error": "insufficient credits"}
    assert result.error == "Hermes Tweet request failed with HTTP 402."


@pytest.mark.asyncio
async def test_hermes_backend_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("X_MCP_READ_BACKEND", "hermes")
    monkeypatch.delenv("XQUIK_API_KEY", raising=False)
    monkeypatch.delenv("HERMES_TWEET_API_KEY", raising=False)

    result = await x.x_get_tweet("123")

    assert result.success is False
    assert result.error == "Set HERMES_TWEET_API_KEY or XQUIK_API_KEY for the Hermes Tweet backend."
    assert FakeAsyncClient.calls == []


@pytest.mark.asyncio
async def test_x_backend_handles_missing_response_body(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("X_MCP_READ_BACKEND", "x")
    monkeypatch.setattr(x, "get_context", EmptySuccessContext)

    result = await x.x_get_tweet("123")

    assert result.success is False
    assert result.error == "Request succeeded without a response body"
