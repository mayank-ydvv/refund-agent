"""CLI: resolve one refund request end to end.

    uv run python -m agent.run "Order #1004 arrived broken" customer@example.com

Uses an in-memory checkpointer, so a case that goes to review stays paused only for this
process; the API uses the Postgres checkpointer so paused cases survive restarts.
"""

import asyncio
import json
import sys

from langgraph.checkpoint.memory import InMemorySaver
from psycopg_pool import AsyncConnectionPool

from agent import log
from agent.graph import build_graph, open_deps, start_ticket
from agent.nodes import Nodes
from db import repo
from settings import Settings


async def main(text: str, email: str) -> int:
    log.configure()
    settings = Settings()
    async with AsyncConnectionPool(settings.database_url, min_size=1, max_size=4) as pool:
        async with pool.connection() as conn:
            await repo.apply_schema(conn)
        async with open_deps(settings, pool) as deps:
            graph = build_graph(Nodes(deps), InMemorySaver())
            result = await start_ticket(graph, text, email)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["status"] != "error" else 1


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit('usage: python -m agent.run "<request text>" <email>')
    sys.exit(asyncio.run(main(sys.argv[1], sys.argv[2])))
