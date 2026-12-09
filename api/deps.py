"""Process-wide resources (DB pools, graph), admin auth and the request rate limit."""

import hmac
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Header, HTTPException, Request
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from agent.graph import Graph, build_graph, open_deps
from agent.nodes import Deps, Nodes
from db import repo
from settings import Settings

DB_TIMEOUT_S = 2.0
RATE_LIMIT = 10  # refund requests
RATE_WINDOW_S = 60.0  # per IP per minute


@dataclass
class Runtime:
    pool: AsyncConnectionPool[Any]
    graph: Graph


RuntimeFactory = Callable[[Settings], AbstractAsyncContextManager[Runtime]]
DepsFactory = Callable[[Settings, AsyncConnectionPool[Any]], AbstractAsyncContextManager[Deps]]


@asynccontextmanager
async def open_runtime(
    settings: Settings, deps_factory: DepsFactory = open_deps
) -> AsyncIterator[Runtime]:
    """App pool + a separate checkpointer pool (it needs autocommit and dict rows)."""
    url = settings.database_url
    async with (
        AsyncConnectionPool(url, min_size=1, max_size=10, timeout=DB_TIMEOUT_S, open=False) as pool,
        AsyncConnectionPool(
            url,
            min_size=1,
            max_size=5,
            timeout=DB_TIMEOUT_S,
            open=False,
            kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
        ) as checkpoint_pool,
    ):
        async with pool.connection() as conn:
            await repo.apply_schema(conn)
        saver = AsyncPostgresSaver(checkpoint_pool)  # type: ignore[arg-type]
        await saver.setup()
        async with deps_factory(settings, pool) as deps:
            yield Runtime(pool=pool, graph=build_graph(Nodes(deps), saver))


def get_runtime(request: Request) -> Runtime:
    runtime: Runtime = request.app.state.runtime
    return runtime


def require_admin(request: Request, x_admin_key: Annotated[str | None, Header()] = None) -> None:
    expected: str = request.app.state.settings.admin_api_key.get_secret_value()
    if x_admin_key is None or not hmac.compare_digest(x_admin_key.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="admin key required")


class RateLimiter:
    """Sliding window per key, in memory: right for one API process (see DECISIONS.md)."""

    def __init__(
        self,
        limit: int = RATE_LIMIT,
        window_s: float = RATE_WINDOW_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limit = limit
        self._window = window_s
        self._clock = clock
        self._hits: defaultdict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = self._clock()
        hits = self._hits[key]
        while hits and hits[0] <= now - self._window:
            hits.popleft()
        if len(hits) >= self._limit:
            return False
        hits.append(now)
        return True


def rate_limited(request: Request) -> None:
    limiter: RateLimiter = request.app.state.rate_limiter
    ip = request.client.host if request.client else "unknown"
    if not limiter.allow(ip):
        raise HTTPException(status_code=429, detail="too many requests, try again in a minute")
