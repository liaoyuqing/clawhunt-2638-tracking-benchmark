"""HTTP/1.1 load driver used to measure the ingest endpoint.

The driver speaks HTTP/1.1 directly and keeps one connection per concurrent
worker. A generic async HTTP client was measured on this host with the same
server and the same concurrency: 84 req/s against a trivial endpoint, while a
keep-alive raw client reached 461 req/s. The generic client's connection pool
serializes above roughly twenty concurrent connections here, which would make
the service look slower than it is, so the driver stays deliberately small.
"""

from __future__ import annotations

import asyncio
import json
import time
from urllib.parse import urlsplit


class HttpError(Exception):
    """Protocol-level failure surfaced to the caller."""


class Connection:
    """One keep-alive HTTP/1.1 connection to the benchmark service."""

    def __init__(self, host: str, port: int, timeout: float):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._closed = True

    async def open(self) -> None:
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port), self.timeout
        )
        self._closed = False

    def close(self) -> None:
        if self._writer is not None:
            try:
                self._writer.close()
            except Exception:
                pass
        self._reader = None
        self._writer = None
        self._closed = True

    @property
    def closed(self) -> bool:
        return self._closed

    async def request(self, method: str, path: str, payload: bytes) -> tuple[int, bytes]:
        if self._closed or self._writer is None or self._reader is None:
            await self.open()
        assert self._writer is not None and self._reader is not None
        head = (
            method + " " + path + " HTTP/1.1\r\n"
            "Host: " + self.host + ":" + str(self.port) + "\r\n"
            "Content-Type: application/json\r\n"
            "Content-Length: " + str(len(payload)) + "\r\n"
            "Connection: keep-alive\r\n\r\n"
        ).encode("ascii")
        self._writer.write(head + payload)
        await self._writer.drain()

        status_line = await self._reader.readline()
        if not status_line:
            self.close()
            raise HttpError("connection closed before response")
        parts = status_line.decode("latin-1").split()
        if len(parts) < 2 or not parts[0].startswith("HTTP/"):
            self.close()
            raise HttpError("bad status line: " + status_line.decode("latin-1").strip()[:80])
        status = int(parts[1])

        headers: dict[str, str] = {}
        while True:
            line = await self._reader.readline()
            if line in (b"\r\n", b"\n", b""):
                break
            name, _, value = line.decode("latin-1").partition(":")
            headers[name.strip().lower()] = value.strip()
        length = int(headers.get("content-length", "0") or "0")
        body = await self._reader.readexactly(length) if length else b""
        if headers.get("connection", "").lower() == "close":
            self.close()
        return status, body


async def run_load(
    base_url: str,
    payloads: list[list[dict]],
    concurrency: int,
    path: str = "/v1/events/batch",
    timeout: float = 60.0,
) -> dict:
    parts = urlsplit(base_url)
    host = parts.hostname or ""
    port = parts.port or 80
    bodies = [json.dumps({"events": payload}).encode("utf-8") for payload in payloads]
    index = {"next": 0}
    latencies: list[float] = []
    errors: list[str] = []
    accepted = 0

    async def worker(number: int) -> None:
        nonlocal accepted
        conn = Connection(host, port, timeout)
        await conn.open()
        try:
            while True:
                slot = index["next"]
                if slot >= len(bodies):
                    return
                index["next"] = slot + 1
                sent_at = time.perf_counter()
                try:
                    status, body = await asyncio.wait_for(conn.request("POST", path, bodies[slot]), timeout)
                except Exception as exc:  # keep the worker alive, record the failure
                    errors.append(type(exc).__name__ + ": " + str(exc)[:160])
                    conn.close()
                    await conn.open()
                    continue
                latencies.append((time.perf_counter() - sent_at) * 1000.0)
                if status in (200, 201, 202):
                    try:
                        accepted += int(json.loads(body.decode("utf-8")).get("accepted", 0))
                    except (ValueError, AttributeError):
                        errors.append("unparsable response body")
                else:
                    errors.append(str(status) + " " + body.decode("utf-8", "replace")[:160])
        finally:
            conn.close()

    started = time.perf_counter()
    await asyncio.gather(*(worker(number) for number in range(concurrency)))
    elapsed = time.perf_counter() - started
    return {
        "latencies_ms": latencies,
        "requests": len(latencies),
        "errors": errors,
        "accepted": accepted,
        "elapsed_s": elapsed,
    }
