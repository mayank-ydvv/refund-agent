from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from psycopg_pool import AsyncConnectionPool

from api.deps import DB_TIMEOUT_S, get_pool, make_pool
from settings import Settings

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"

PoolFactory = Callable[[str], AsyncConnectionPool]


def create_app(pool_factory: PoolFactory = make_pool, apply_schema: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        settings = Settings()  # type: ignore[call-arg]  # values come from the environment
        pool = pool_factory(settings.database_url)
        await pool.open()
        if apply_schema:
            async with pool.connection() as conn:
                await conn.execute(SCHEMA_PATH.read_text())  # type: ignore[arg-type]  # trusted local file
        app.state.settings = settings
        app.state.pool = pool
        yield
        await pool.close()

    app = FastAPI(title="Refund Agent", lifespan=lifespan)

    @app.get("/health")
    async def health(pool: Annotated[AsyncConnectionPool, Depends(get_pool)]) -> JSONResponse:
        try:
            async with pool.connection(timeout=DB_TIMEOUT_S) as conn:
                await conn.execute("SELECT 1")
        except Exception:
            return JSONResponse({"status": "error", "db": "down", "config": "ok"}, status_code=503)
        return JSONResponse({"status": "ok", "db": "ok", "config": "ok"})

    return app


app = create_app()
