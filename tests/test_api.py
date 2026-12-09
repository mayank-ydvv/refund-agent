from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi.testclient import TestClient

from api.main import create_app


class StubConn:
    async def execute(self, query: str) -> None:
        return None


class StubPool:
    def __init__(self, db_up: bool) -> None:
        self.db_up = db_up

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    @asynccontextmanager
    async def connection(self, timeout: float | None = None) -> AsyncIterator[StubConn]:
        if not self.db_up:
            raise TimeoutError("db down")
        yield StubConn()


def client(db_up: bool) -> TestClient:
    app = create_app(pool_factory=lambda _url: StubPool(db_up), apply_schema=False)  # type: ignore[arg-type,return-value]
    return TestClient(app)


def test_health_ok(env: dict[str, str]) -> None:
    with client(db_up=True) as c:
        resp = c.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "db": "ok", "config": "ok"}


def test_health_db_down(env: dict[str, str]) -> None:
    with client(db_up=False) as c:
        resp = c.get("/health")
    assert resp.status_code == 503
    assert resp.json()["db"] == "down"
