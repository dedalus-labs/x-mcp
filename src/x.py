# Copyright (c) 2025 Dedalus Labs, Inc. and its contributors
# SPDX-License-Identifier: MIT

"""X (Twitter) API operations for MCP server.

Read-only access to the X API v2 using Bearer Token (App-Only) authentication.

Authentication environment variables:
    X_BEARER_TOKEN: Bearer Token from X Developer Portal for the default backend
    XQUIK_API_KEY: API key for the optional Hermes Tweet/Xquik backend
"""

import os
from typing import Any, cast
from urllib.parse import urlencode

from dedalus_mcp import HttpMethod, HttpRequest, get_context, tool
from dedalus_mcp.auth import Connection, SecretKeys
from dotenv import load_dotenv
import httpx
from pydantic import BaseModel


load_dotenv()

HERMES_DEFAULT_BASE_URL = "https://xquik.com"
HERMES_DEFAULT_TIMEOUT = 30.0
HERMES_BACKEND_NAMES = {"hermes", "xquik"}
HERMES_MAX_PAGE_SIZE = 200
HTTP_GET = cast("HttpMethod", HttpMethod.GET)
HTTP_ERROR_STATUS = 400
MAX_BATCH_IDS = 100
USER_ROUTE_PARTS = 2
X_AUTH_ENVIRONMENT_KEY = "X_BEARER_TOKEN"


# --- Connection --------------------------------------------------------------

x_api = Connection(
    name="x",
    secrets=SecretKeys(token=X_AUTH_ENVIRONMENT_KEY),
    base_url="https://api.x.com/2",
    auth_header_format="Bearer {api_key}",
)


# --- Response Models ---------------------------------------------------------


class XResult(BaseModel):
    """Generic X API result."""

    success: bool
    data: Any = None
    error: str | None = None


class User(BaseModel):
    """X user profile."""

    id: str
    username: str
    name: str
    description: str | None = None
    public_metrics: dict[str, int] | None = None


class Tweet(BaseModel):
    """X tweet/post."""

    id: str
    text: str
    author_id: str | None = None
    created_at: str | None = None
    public_metrics: dict[str, int] | None = None


# --- Helper ------------------------------------------------------------------


async def _request(method: HttpMethod, path: str, params: dict[str, Any] | None = None) -> XResult:
    """Make an X API request via the enclave dispatch."""
    if method == HTTP_GET and _uses_hermes_backend():
        return await _hermes_request(path, params)

    ctx = get_context()

    # Build path with query params
    if params:
        query_string = urlencode({k: v for k, v in params.items() if v is not None})
        if query_string:
            path = f"{path}?{query_string}"

    request = HttpRequest(method=method, path=path)
    response = await ctx.dispatch("x", request)

    if response.success and response.response is not None:
        return XResult(success=True, data=response.response.body)
    if response.success:
        return XResult(success=False, error="Request succeeded without a response body")

    msg = response.error.message if response.error else "Request failed"
    return XResult(success=False, error=msg)


def _uses_hermes_backend() -> bool:
    """Return True when the optional Hermes Tweet backend should handle reads."""
    backend = os.getenv("X_MCP_READ_BACKEND", "").strip().lower()
    if backend in HERMES_BACKEND_NAMES:
        return True
    if backend == "x":
        return False
    return bool(_hermes_api_key()) and not bool(os.getenv("X_BEARER_TOKEN"))


def _hermes_api_key() -> str:
    return os.getenv("HERMES_TWEET_API_KEY") or os.getenv("XQUIK_API_KEY") or ""


def _hermes_base_url() -> str:
    return (os.getenv("HERMES_TWEET_BASE_URL") or os.getenv("XQUIK_BASE_URL") or HERMES_DEFAULT_BASE_URL).rstrip("/")


def _hermes_timeout() -> float:
    raw_timeout = os.getenv("HERMES_TWEET_TIMEOUT") or os.getenv("XQUIK_TIMEOUT")
    if raw_timeout is None:
        return HERMES_DEFAULT_TIMEOUT
    try:
        return max(1.0, float(raw_timeout))
    except ValueError:
        return HERMES_DEFAULT_TIMEOUT


def _hermes_headers(api_key: str) -> dict[str, str]:
    if api_key.startswith("xq_"):
        return {"x-api-key": api_key}
    return {"Authorization": f"Bearer {api_key}"}


def _hermes_page_size(value: object) -> int | None:
    if not isinstance(value, (int, str)):
        return None
    try:
        page_size = int(value)
    except (TypeError, ValueError):
        return None
    return max(1, min(HERMES_MAX_PAGE_SIZE, page_size))


async def _hermes_request(path: str, params: dict[str, Any] | None = None) -> XResult:
    api_key = _hermes_api_key()
    if not api_key:
        return XResult(success=False, error="Set HERMES_TWEET_API_KEY or XQUIK_API_KEY for the Hermes Tweet backend.")

    hermes_path, hermes_params = _hermes_route(path, params or {})
    if hermes_path is None:
        return XResult(success=False, error=f"Hermes Tweet backend does not support {path}.")

    try:
        async with httpx.AsyncClient(timeout=_hermes_timeout()) as client:
            response = await client.get(
                f"{_hermes_base_url()}{hermes_path}", headers=_hermes_headers(api_key), params=hermes_params
            )
    except httpx.TimeoutException:
        return XResult(success=False, error="Hermes Tweet request timed out.")
    except httpx.HTTPError as exc:
        return XResult(success=False, error=f"Hermes Tweet request failed: {exc}")

    body = _response_body(response)
    if response.status_code >= HTTP_ERROR_STATUS:
        return XResult(success=False, data=body, error=f"Hermes Tweet request failed with HTTP {response.status_code}.")
    return XResult(success=True, data=body)


def _response_body(response: httpx.Response) -> object:
    try:
        return response.json()
    except ValueError:
        return response.text


def _hermes_route(path: str, params: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
    filtered = {key: value for key, value in params.items() if value is not None}

    if path == "/tweets" or path.startswith("/tweets/"):
        return _hermes_tweet_route(path, filtered)

    if path == "/users":
        return "/api/v1/x/users/batch", {"ids": filtered.get("ids", "")}

    if path.startswith("/users/by/username/"):
        username = path.removeprefix("/users/by/username/")
        return f"/api/v1/x/users/{username}", {}

    if path.startswith("/users/"):
        return _hermes_user_route(path, filtered)

    return None, {}


def _hermes_tweet_route(path: str, params: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
    if path == "/tweets/search/recent":
        return "/api/v1/x/tweets/search", {
            "q": params.get("query", ""),
            "limit": _hermes_page_size(params.get("max_results")),
            "queryType": "Latest",
        }

    if path == "/tweets":
        return "/api/v1/x/tweets", {"ids": params.get("ids", "")}

    if path.startswith("/tweets/") and "/" not in path.removeprefix("/tweets/"):
        tweet_id = path.removeprefix("/tweets/")
        return f"/api/v1/x/tweets/{tweet_id}", {}

    return None, {}


def _hermes_user_route(path: str, params: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
    parts = path.removeprefix("/users/").split("/")
    user_id = parts[0]
    if len(parts) == 1:
        return f"/api/v1/x/users/{user_id}", {}
    if len(parts) != USER_ROUTE_PARTS:
        return None, {}

    endpoint = parts[1]
    if endpoint in {"tweets", "mentions"}:
        return f"/api/v1/x/users/{user_id}/{endpoint}", {"pageSize": _hermes_page_size(params.get("max_results"))}
    if endpoint in {"followers", "following"}:
        return f"/api/v1/x/users/{user_id}/{endpoint}", {"pageSize": _hermes_page_size(params.get("max_results"))}

    return None, {}


# --- User Tools --------------------------------------------------------------


@tool(description="Get a user by their ID")
async def x_get_user(user_id: str) -> XResult:
    """Get a user's profile by their numeric ID.

    Args:
        user_id: The numeric ID of the user (e.g., "12345678")
    """
    return await _request(
        HTTP_GET, f"/users/{user_id}", params={"user.fields": "description,public_metrics,created_at"}
    )


@tool(description="Get a user by their username")
async def x_get_user_by_username(username: str) -> XResult:
    """Get a user's profile by their username (handle).

    Args:
        username: The username without @ (e.g., "elonmusk")
    """
    return await _request(
        HTTP_GET, f"/users/by/username/{username}", params={"user.fields": "description,public_metrics,created_at"}
    )


@tool(description="Get multiple users by their IDs")
async def x_get_users(user_ids: list[str]) -> XResult:
    """Get multiple users by their numeric IDs.

    Args:
        user_ids: List of numeric user IDs (max 100)
    """
    if len(user_ids) > MAX_BATCH_IDS:
        return XResult(success=False, error="Maximum 100 user IDs allowed")

    return await _request(
        HTTP_GET, "/users", params={"ids": ",".join(user_ids), "user.fields": "description,public_metrics,created_at"}
    )


# --- Tweet Tools -------------------------------------------------------------


@tool(description="Get a tweet by its ID")
async def x_get_tweet(tweet_id: str) -> XResult:
    """Get a single tweet by its ID.

    Args:
        tweet_id: The numeric ID of the tweet
    """
    return await _request(
        HTTP_GET,
        f"/tweets/{tweet_id}",
        params={
            "tweet.fields": "author_id,created_at,public_metrics,entities",
            "expansions": "author_id",
            "user.fields": "username,name",
        },
    )


@tool(description="Get multiple tweets by their IDs")
async def x_get_tweets(tweet_ids: list[str]) -> XResult:
    """Get multiple tweets by their IDs.

    Args:
        tweet_ids: List of numeric tweet IDs (max 100)
    """
    if len(tweet_ids) > MAX_BATCH_IDS:
        return XResult(success=False, error="Maximum 100 tweet IDs allowed")

    return await _request(
        HTTP_GET,
        "/tweets",
        params={
            "ids": ",".join(tweet_ids),
            "tweet.fields": "author_id,created_at,public_metrics,entities",
            "expansions": "author_id",
            "user.fields": "username,name",
        },
    )


@tool(description="Get a user's recent tweets")
async def x_get_user_tweets(user_id: str, max_results: int = 10) -> XResult:
    """Get a user's recent tweets.

    Args:
        user_id: The numeric ID of the user
        max_results: Number of tweets to return (10-100, default 10)
    """
    max_results = max(10, min(100, max_results))

    return await _request(
        HTTP_GET,
        f"/users/{user_id}/tweets",
        params={"max_results": str(max_results), "tweet.fields": "created_at,public_metrics,entities"},
    )


@tool(description="Get tweets mentioning a user")
async def x_get_user_mentions(user_id: str, max_results: int = 10) -> XResult:
    """Get recent tweets mentioning a user.

    Args:
        user_id: The numeric ID of the user
        max_results: Number of tweets to return (10-100, default 10)
    """
    max_results = max(10, min(100, max_results))

    return await _request(
        HTTP_GET,
        f"/users/{user_id}/mentions",
        params={
            "max_results": str(max_results),
            "tweet.fields": "author_id,created_at,public_metrics",
            "expansions": "author_id",
            "user.fields": "username,name",
        },
    )


# --- Search Tools ------------------------------------------------------------


@tool(description="Search recent tweets (last 7 days)")
async def x_search_recent(query: str, max_results: int = 10) -> XResult:
    """Search for tweets from the last 7 days.

    Args:
        query: Search query (supports X search operators)
        max_results: Number of results (10-100, default 10)
    """
    max_results = max(10, min(100, max_results))

    return await _request(
        HTTP_GET,
        "/tweets/search/recent",
        params={
            "query": query,
            "max_results": str(max_results),
            "tweet.fields": "author_id,created_at,public_metrics,entities",
            "expansions": "author_id",
            "user.fields": "username,name",
        },
    )


@tool(description="Count tweets matching a query (last 7 days)")
async def x_count_recent(query: str) -> XResult:
    """Count tweets matching a query from the last 7 days.

    Args:
        query: Search query (supports X search operators)
    """
    return await _request(HTTP_GET, "/tweets/counts/recent", params={"query": query})


# --- Follower Tools ----------------------------------------------------------


@tool(description="Get a user's followers")
async def x_get_followers(user_id: str, max_results: int = 100) -> XResult:
    """Get a user's followers.

    Args:
        user_id: The numeric ID of the user
        max_results: Number of followers to return (1-1000, default 100)
    """
    max_results = max(1, min(1000, max_results))

    return await _request(
        HTTP_GET,
        f"/users/{user_id}/followers",
        params={"max_results": str(max_results), "user.fields": "description,public_metrics,created_at"},
    )


@tool(description="Get users a user is following")
async def x_get_following(user_id: str, max_results: int = 100) -> XResult:
    """Get users that a user is following.

    Args:
        user_id: The numeric ID of the user
        max_results: Number of users to return (1-1000, default 100)
    """
    max_results = max(1, min(1000, max_results))

    return await _request(
        HTTP_GET,
        f"/users/{user_id}/following",
        params={"max_results": str(max_results), "user.fields": "description,public_metrics,created_at"},
    )


# --- List Tools --------------------------------------------------------------


@tool(description="Get a list by its ID")
async def x_get_list(list_id: str) -> XResult:
    """Get details about a list.

    Args:
        list_id: The numeric ID of the list
    """
    return await _request(
        HTTP_GET,
        f"/lists/{list_id}",
        params={"list.fields": "description,follower_count,member_count,owner_id,created_at"},
    )


@tool(description="Get tweets from a list")
async def x_get_list_tweets(list_id: str, max_results: int = 10) -> XResult:
    """Get recent tweets from a list.

    Args:
        list_id: The numeric ID of the list
        max_results: Number of tweets to return (1-100, default 10)
    """
    max_results = max(1, min(100, max_results))

    return await _request(
        HTTP_GET,
        f"/lists/{list_id}/tweets",
        params={
            "max_results": str(max_results),
            "tweet.fields": "author_id,created_at,public_metrics",
            "expansions": "author_id",
            "user.fields": "username,name",
        },
    )


@tool(description="Get lists owned by a user")
async def x_get_user_lists(user_id: str, max_results: int = 100) -> XResult:
    """Get lists owned by a user.

    Args:
        user_id: The numeric ID of the user
        max_results: Number of lists to return (1-100, default 100)
    """
    max_results = max(1, min(100, max_results))

    return await _request(
        HTTP_GET,
        f"/users/{user_id}/owned_lists",
        params={"max_results": str(max_results), "list.fields": "description,follower_count,member_count,created_at"},
    )


# --- Export ------------------------------------------------------------------

x_tools = [
    # Users
    x_get_user,
    x_get_user_by_username,
    x_get_users,
    # Tweets
    x_get_tweet,
    x_get_tweets,
    x_get_user_tweets,
    x_get_user_mentions,
    # Search
    x_search_recent,
    x_count_recent,
    # Followers
    x_get_followers,
    x_get_following,
    # Lists
    x_get_list,
    x_get_list_tweets,
    x_get_user_lists,
]
