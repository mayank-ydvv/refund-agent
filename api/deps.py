from fastapi import Request
from psycopg_pool import AsyncConnectionPool

DB_TIMEOUT_S = 2.0


def make_pool(database_url: str) -> AsyncConnectionPool:
    return AsyncConnectionPool(
        database_url, min_size=1, max_size=10, timeout=DB_TIMEOUT_S, open=False
    )


def get_pool(request: Request) -> AsyncConnectionPool:
    pool: AsyncConnectionPool = request.app.state.pool
    return pool
