"""FastAPI ingest service: batch validation, async accept, write-behind COPY.

Two paths share one validation layer:

* POST /v1/events/batch      accepts a batch, returns 202, and lets a single
                             background writer flush the backlog with COPY.
* POST /v1/events/batch-sync writes the batch before responding (201).

Batch size 0 and batches above BATCH_MAX are rejected with a machine-readable
error code; the same event_id inside one batch or across retries is stored once.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import db
from .config import BATCH_MAX
from .generator import rows_to_csv


class EventIn(BaseModel):
    event_id: str = Field(min_length=8, max_length=64)
    org_id: uuid.UUID
    site_id: uuid.UUID
    contact_id: uuid.UUID
    event_name: str = Field(min_length=1, max_length=64)
    occurred_at: datetime
    props: dict[str, Any] = Field(default_factory=dict)


class BatchIn(BaseModel):
    events: list[EventIn]


def _validate_batch(batch: BatchIn) -> None:
    size = len(batch.events)
    if size == 0:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "batch_empty",
                "message": "events must contain between 1 and " + str(BATCH_MAX) + " items",
                "received": 0,
                "limit": BATCH_MAX,
            },
        )
    if size > BATCH_MAX:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "batch_too_large",
                "message": "events must contain between 1 and " + str(BATCH_MAX) + " items",
                "received": size,
                "limit": BATCH_MAX,
            },
        )


def _unique_rows(batch: BatchIn) -> tuple[list[dict], int]:
    rows: list[dict] = []
    seen: set[str] = set()
    duplicates = 0
    for event in batch.events:
        key = str(event.org_id) + "|" + event.event_id
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        rows.append(
            {
                "event_id": event.event_id,
                "org_id": str(event.org_id),
                "site_id": str(event.site_id),
                "contact_id": str(event.contact_id),
                "event_name": event.event_name,
                "occurred_at": event.occurred_at.isoformat(),
                "props": event.props,
            }
        )
    return rows, duplicates


class IngestPipeline:
    """Single background writer that drains accepted batches with COPY."""

    def __init__(self, dsn: str, flush_rows: int = 5000, max_pending_rows: int = 4_000_000):
        self._dsn = dsn
        self._flush_rows = flush_rows
        self._max_pending_rows = max_pending_rows
        self._queue: asyncio.Queue = asyncio.Queue()
        self._task: asyncio.Task | None = None
        self._local = threading.local()
        self._stopping = False
        self.pending_rows = 0
        self.flushed_rows = 0
        self.inserted_rows = 0
        self.duplicate_rows = 0
        self.flushes = 0
        self.flush_seconds = 0.0
        self.flush_durations: list[float] = []
        self.errors: list[str] = []

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stopping = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    def submit(self, rows: list[dict]) -> int:
        if self.pending_rows + len(rows) > self._max_pending_rows:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "pipeline_backlog",
                    "message": "accepted backlog is full, retry later",
                    "pending_rows": self.pending_rows,
                },
            )
        self._queue.put_nowait(rows)
        self.pending_rows += len(rows)
        return len(rows)

    async def wait_drained(self, timeout: float = 1800.0) -> float:
        started = time.perf_counter()
        while self.pending_rows > 0:
            if time.perf_counter() - started > timeout:
                raise TimeoutError("pipeline did not drain in time")
            await asyncio.sleep(0.02)
        return time.perf_counter() - started

    async def _run(self) -> None:
        while True:
            item = await self._queue.get()
            batch: list[dict] = list(item)
            while len(batch) < self._flush_rows:
                try:
                    nxt = self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                batch.extend(nxt)
            started = time.perf_counter()
            try:
                inserted, rejected = await asyncio.to_thread(self._flush, batch)
            except Exception as exc:  # keep the pipeline alive and surface the error
                self.errors.append(type(exc).__name__ + ": " + str(exc)[:200])
                self.pending_rows -= len(batch)
                continue
            elapsed = time.perf_counter() - started
            self.flush_seconds += elapsed
            self.flush_durations.append(elapsed)
            self.flushes += 1
            self.flushed_rows += len(batch)
            self.inserted_rows += inserted
            self.duplicate_rows += rejected
            self.pending_rows -= len(batch)

    def _flush(self, batch: list[dict]) -> tuple[int, int]:
        conn = getattr(self._local, "conn", None)
        if conn is None or conn.closed:
            conn = db.connect(self._dsn)
            self._local.conn = conn
            self._local.stage_ready = False
        csv_text = rows_to_csv(batch)
        inserted = db.flush_rows(conn, csv_text, stage=not self._local.stage_ready)
        self._local.stage_ready = True
        return inserted, len(batch) - inserted


_sync_local = threading.local()


def _sync_write(dsn: str, rows: list[dict]) -> int:
    conn = getattr(_sync_local, "conn", None)
    if conn is None or conn.closed:
        conn = db.connect(dsn)
        _sync_local.conn = conn
        _sync_local.stage_ready = False
    inserted = db.flush_rows(conn, rows_to_csv(rows), stage=not _sync_local.stage_ready)
    _sync_local.stage_ready = True
    return inserted


def create_app(pipeline: IngestPipeline | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if pipeline is not None:
            await pipeline.start()
        try:
            yield
        finally:
            if pipeline is not None:
                await pipeline.stop()

    app = FastAPI(title="Tracking ingest benchmark", version="1.0.0", lifespan=lifespan)
    app.state.pipeline = pipeline
    app.state.sync_flushes = 0

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    @app.post("/v1/events/batch", status_code=202)
    async def ingest_async(batch: BatchIn) -> dict:
        _validate_batch(batch)
        rows, duplicates = _unique_rows(batch)
        if pipeline is None:
            raise HTTPException(status_code=503, detail={"code": "pipeline_disabled"})
        accepted = pipeline.submit(rows)
        return {
            "accepted": accepted,
            "duplicates_in_batch": duplicates,
            "mode": "async",
            "backlog_rows": pipeline.pending_rows,
        }

    @app.post("/v1/events/batch-sync", status_code=201)
    async def ingest_sync(batch: BatchIn) -> dict:
        _validate_batch(batch)
        rows, duplicates = _unique_rows(batch)
        if pipeline is None:
            raise HTTPException(status_code=503, detail={"code": "pipeline_disabled"})
        inserted = await asyncio.to_thread(_sync_write, pipeline._dsn, rows)
        app.state.sync_flushes += 1
        return {
            "accepted": inserted,
            "duplicates_in_batch": duplicates,
            "duplicate_rows": len(rows) - inserted,
            "mode": "sync",
        }

    def _pipeline_state() -> dict:
        state = {
            "pending_rows": 0,
            "flushed_rows": 0,
            "inserted_rows": 0,
            "duplicate_rows": 0,
            "flushes": 0,
            "flush_seconds": 0.0,
            "errors": 0,
            "error_sample": [],
            "sync_flushes": app.state.sync_flushes,
        }
        if pipeline is not None:
            state.update(
                {
                    "pending_rows": pipeline.pending_rows,
                    "flushed_rows": pipeline.flushed_rows,
                    "inserted_rows": pipeline.inserted_rows,
                    "duplicate_rows": pipeline.duplicate_rows,
                    "flushes": pipeline.flushes,
                    "flush_seconds": round(pipeline.flush_seconds, 3),
                    "errors": len(pipeline.errors),
                    "error_sample": pipeline.errors[:2],
                }
            )
        return state

    @app.get("/v1/stats")
    async def stats() -> dict:
        return _pipeline_state()

    @app.post("/v1/drain")
    async def drain(limit: float = 1800.0) -> dict:
        if pipeline is None:
            raise HTTPException(status_code=503, detail={"code": "pipeline_disabled"})
        seconds = await pipeline.wait_drained(timeout=limit)
        state = _pipeline_state()
        state["drained_seconds"] = round(seconds, 3)
        return state

    return app
