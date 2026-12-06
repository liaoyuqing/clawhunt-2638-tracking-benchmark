"""Entry point for the ingest service child process.

Binds an ephemeral port on the loopback interface and prints one line

    PORT <number>

so the parent process can start sending batches. The service is a normal
uvicorn worker: one process, one event loop, async accept, write-behind COPY.
"""

from __future__ import annotations

import asyncio
import os
import sys

import uvicorn

from . import config
from .api import IngestPipeline, create_app


async def serve() -> int:
    dsn = config.database_url()
    app = create_app(IngestPipeline(dsn))
    host = os.environ.get("BENCH_BIND_HOST", "").strip() or config.LOOPBACK_HOST
    options = uvicorn.Config(
        app,
        host=host,
        port=0,
        log_config=None,
        log_level="warning",
        access_log=False,
        lifespan="on",
        workers=1,
    )
    server = uvicorn.Server(options)
    task = asyncio.create_task(server.serve())
    while not server.started:
        if task.done():
            task.result()
        await asyncio.sleep(0.01)
    port = int(server.servers[0].sockets[0].getsockname()[1])
    sys.stdout.write("PORT " + str(port) + "\n")
    sys.stdout.flush()
    await task
    return 0


def main() -> int:
    return asyncio.run(serve())


if __name__ == "__main__":
    sys.exit(main())
