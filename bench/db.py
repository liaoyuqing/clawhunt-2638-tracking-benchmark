"""Database helpers: schema bootstrap, COPY loading, and inspection."""

from __future__ import annotations

import datetime as dt
import time
from pathlib import Path

import psycopg

from .config import BASE_DAY, WINDOW_DAYS

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

STAGE_DDL = (
    "CREATE TEMP TABLE IF NOT EXISTS ingest_stage ("
    "org_id uuid, site_id uuid, contact_id uuid, event_id text, "
    "event_name text, occurred_at timestamptz, props jsonb"
    ") ON COMMIT PRESERVE ROWS"
)

COPY_STAGE_SQL = (
    "COPY ingest_stage (event_id, org_id, site_id, contact_id, event_name, occurred_at, props) "
    "FROM STDIN WITH (FORMAT csv)"
)

COPY_DIRECT_SQL = (
    "COPY events (event_id, org_id, site_id, contact_id, event_name, occurred_at, props) "
    "FROM STDIN WITH (FORMAT csv)"
)

MERGE_SQL = (
    "INSERT INTO events (org_id, site_id, contact_id, event_id, event_name, occurred_at, props) "
    "SELECT org_id, site_id, contact_id, event_id, event_name, occurred_at, props FROM ingest_stage "
    "ON CONFLICT (org_id, event_id, occurred_at) DO NOTHING"
)

ROLLUP_SQL = (
    "INSERT INTO daily_rollup "
    "(day, org_id, contact_id, event_name, event_count, first_seen, last_seen, updated_at) "
    "SELECT (occurred_at AT TIME ZONE 'UTC')::date AS day, org_id, contact_id, event_name, "
    "count(*) AS event_count, min(occurred_at) AS first_seen, max(occurred_at) AS last_seen, now() "
    "FROM events "
    "WHERE deleted_at IS NULL AND occurred_at >= %(start)s AND occurred_at < %(end)s "
    "GROUP BY 1, 2, 3, 4 "
    "ON CONFLICT (day, org_id, contact_id, event_name) DO UPDATE SET "
    "event_count = excluded.event_count, first_seen = excluded.first_seen, "
    "last_seen = excluded.last_seen, updated_at = excluded.updated_at"
)

ROLLUP_EXPECTED_SQL = (
    "SELECT count(*) FROM ("
    "SELECT (occurred_at AT TIME ZONE 'UTC')::date AS day, org_id, contact_id, event_name "
    "FROM events WHERE deleted_at IS NULL AND occurred_at >= %(start)s AND occurred_at < %(end)s "
    "GROUP BY 1, 2, 3, 4) AS grouped"
)


def connect(dsn: str, autocommit: bool = False) -> psycopg.Connection:
    return psycopg.connect(dsn, connect_timeout=30, autocommit=autocommit)


def statements() -> list[str]:
    text = SCHEMA_PATH.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if not line.strip().startswith("--")]
    cleaned = "\n".join(lines)
    return [part.strip() for part in cleaned.split(";") if part.strip()]


def partition_ddl() -> list[str]:
    start = dt.date.fromisoformat(BASE_DAY)
    out = []
    for index in range(WINDOW_DAYS):
        day = start + dt.timedelta(days=index)
        name = "events_p" + day.strftime("%Y%m%d")
        upper = day + dt.timedelta(days=1)
        out.append(
            "CREATE TABLE IF NOT EXISTS " + name + " PARTITION OF events "
            "FOR VALUES FROM ('" + day.isoformat() + "') TO ('" + upper.isoformat() + "')"
        )
    out.append(
        "CREATE TABLE IF NOT EXISTS events_pdefault PARTITION OF events DEFAULT"
    )
    return out


def reset_schema(conn: psycopg.Connection) -> None:
    """Drop and recreate the benchmark tables inside the target database."""
    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS daily_rollup CASCADE")
        cur.execute("DROP TABLE IF EXISTS events CASCADE")
        for statement in statements():
            cur.execute(statement)
        for statement in partition_ddl():
            cur.execute(statement)
    conn.commit()


def ensure_database(admin_dsn: str, dbname: str) -> bool:
    """Create the benchmark database when missing. Never drops anything."""
    conn = psycopg.connect(admin_dsn, connect_timeout=30, autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,))
            exists = cur.fetchone() is not None
            if not exists:
                cur.execute('CREATE DATABASE "' + dbname + '"')
        return not exists
    finally:
        conn.close()


def ensure_stage(conn: psycopg.Connection) -> None:
    with conn.cursor() as cur:
        cur.execute(STAGE_DDL)


def copy_text(conn: psycopg.Connection, sql: str, csv_text: str) -> None:
    with conn.cursor() as cur:
        with cur.copy(sql) as copy:
            copy.write(csv_text)


def merge_stage(conn: psycopg.Connection) -> int:
    with conn.cursor() as cur:
        cur.execute(MERGE_SQL)
        inserted = cur.rowcount
        cur.execute("TRUNCATE ingest_stage")
    return int(inserted)


def flush_rows(conn: psycopg.Connection, csv_text: str, stage: bool = True) -> int:
    """COPY into a temp stage table, then merge with conflict handling."""
    if stage:
        ensure_stage(conn)
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute("TRUNCATE ingest_stage")
        copy_text(conn, COPY_STAGE_SQL, csv_text)
        inserted = merge_stage(conn)
    conn.commit()
    return inserted


def copy_direct(conn: psycopg.Connection, chunks) -> float:
    """COPY straight into events. No dedupe: measures the raw ingest ceiling."""
    started = time.perf_counter()
    with conn.transaction():
        for chunk in chunks:
            copy_text(conn, COPY_DIRECT_SQL, chunk)
    conn.commit()
    return time.perf_counter() - started


def copy_merge(conn: psycopg.Connection, chunks) -> tuple[float, int]:
    """COPY into the temp stage table in chunks, then one merge. Dedupe-safe."""
    ensure_stage(conn)
    started = time.perf_counter()
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute("TRUNCATE ingest_stage")
        for chunk in chunks:
            copy_text(conn, COPY_STAGE_SQL, chunk)
        inserted = merge_stage(conn)
    conn.commit()
    return time.perf_counter() - started, inserted


def copy_merge_sharded(conn: psycopg.Connection, chunks, shard_rows: int) -> tuple[float, int, list[dict]]:
    """COPY+dedupe one fixed-size shard per transaction and time every shard.

    Each shard runs TRUNCATE stage, COPY, INSERT SELECT merge and COMMIT exactly
    like the worker does for one flush, so the per-shard seconds are real wall
    clock latency (including commit), not a throughput reciprocal.
    """
    ensure_stage(conn)
    samples: list[dict] = []
    inserted_total = 0
    started = time.perf_counter()
    for chunk in chunks:
        rows = chunk.count("\n")
        shard_started = time.perf_counter()
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("TRUNCATE ingest_stage")
            copy_text(conn, COPY_STAGE_SQL, chunk)
            inserted = merge_stage(conn)
        conn.commit()
        seconds = time.perf_counter() - shard_started
        samples.append({"rows": rows, "seconds": seconds, "inserted": inserted})
        inserted_total += inserted
    return time.perf_counter() - started, inserted_total, samples


def count_events(conn: psycopg.Connection, where: str = "", params=None) -> int:
    sql = "SELECT count(*) FROM events"
    if where:
        sql = sql + " WHERE " + where
    with conn.cursor() as cur:
        cur.execute(sql, params or ())
        return int(cur.fetchone()[0])


def truncate_events(conn: psycopg.Connection) -> None:
    with conn.cursor() as cur:
        cur.execute("TRUNCATE events")
        cur.execute("TRUNCATE daily_rollup")
    conn.commit()


def table_sizes(conn: psycopg.Connection) -> dict:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT coalesce(sum(pg_total_relation_size(i.inhrelid)), 0) FROM pg_inherits i "
            "WHERE i.inhparent = 'events'::regclass"
        )
        events_bytes = int(cur.fetchone()[0])
        cur.execute("SELECT pg_total_relation_size('daily_rollup')")
        rollup_bytes = int(cur.fetchone()[0])
        cur.execute(
            "SELECT count(*) FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "WHERE i.inhparent = 'events'::regclass"
        )
        partitions = int(cur.fetchone()[0])
    return {
        "events_total_mb": round(events_bytes / 1048576.0, 1),
        "rollup_total_mb": round(rollup_bytes / 1048576.0, 1),
        "partitions": partitions,
    }


def server_facts(conn: psycopg.Connection) -> dict:
    with conn.cursor() as cur:
        cur.execute("SHOW server_version")
        version = cur.fetchone()[0]
        cur.execute("SELECT current_setting('shared_buffers'), current_setting('max_connections')")
        shared_buffers, max_connections = cur.fetchone()
    return {
        "pg_version": str(version),
        "shared_buffers": str(shared_buffers),
        "max_connections": str(max_connections),
    }


def run_rollup(conn: psycopg.Connection, start: dt.datetime, end: dt.datetime) -> dict:
    params = {"start": start, "end": end}
    with conn.cursor() as cur:
        cur.execute("TRUNCATE daily_rollup")
    conn.commit()
    started = time.perf_counter()
    with conn.cursor() as cur:
        cur.execute(ROLLUP_SQL, params)
        inserted = cur.rowcount
    conn.commit()
    seconds = time.perf_counter() - started
    with conn.cursor() as cur:
        cur.execute(ROLLUP_EXPECTED_SQL, params)
        expected = int(cur.fetchone()[0])
        cur.execute("SELECT count(*), coalesce(sum(event_count), 0) FROM daily_rollup")
        stored_rows, stored_events = cur.fetchone()
    return {
        "seconds": seconds,
        "rows": int(stored_rows),
        "inserted_rowcount": int(inserted),
        "expected_rows": expected,
        "stored_event_count": int(stored_events),
        "consistent": int(stored_rows) == expected,
    }


def explain_one_day(conn: psycopg.Connection, start: dt.datetime, end: dt.datetime) -> list[str]:
    def literal(value: dt.datetime) -> str:
        return "'" + value.astimezone(dt.timezone.utc).isoformat() + "'::timestamptz"

    sql = (
        "EXPLAIN (COSTS OFF) SELECT count(*) FROM events "
        "WHERE deleted_at IS NULL AND occurred_at >= " + literal(start)
        + " AND occurred_at < " + literal(end)
    )
    with conn.cursor() as cur:
        cur.execute(sql)
        return [row[0] for row in cur.fetchall()]
