"""P95 query benchmarks: recent events by contact, and counts by event name."""

from __future__ import annotations

import datetime as dt
import random
import time

import psycopg

from . import db
from .config import WINDOW_DAYS
from .stats import summarize

CONTACT_SQL = (
    "SELECT id, event_name, occurred_at, props FROM events "
    "WHERE org_id = %(org)s AND contact_id = %(contact)s AND deleted_at IS NULL "
    "ORDER BY occurred_at DESC LIMIT 50"
)

EVENT_COUNT_SQL = (
    "SELECT count(*) FROM events WHERE org_id = %(org)s AND event_name = %(name)s "
    "AND occurred_at >= %(start)s AND occurred_at < %(end)s AND deleted_at IS NULL"
)

EVENT_PAGE_SQL = (
    "SELECT id, contact_id, occurred_at FROM events WHERE org_id = %(org)s "
    "AND event_name = %(name)s AND occurred_at >= %(start)s AND occurred_at < %(end)s "
    "AND deleted_at IS NULL ORDER BY occurred_at DESC LIMIT 50"
)


def sample_contacts(conn: psycopg.Connection, limit: int = 40) -> list[tuple[str, str]]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT org_id::text, contact_id::text FROM events WHERE deleted_at IS NULL "
            "GROUP BY 1, 2 ORDER BY count(*) DESC LIMIT %s",
            (limit,),
        )
        return [(row[0], row[1]) for row in cur.fetchall()]


def sample_event_names(conn: psycopg.Connection) -> list[tuple[str, str]]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT org_id::text, event_name FROM events WHERE deleted_at IS NULL "
            "GROUP BY 1, 2 ORDER BY count(*) DESC"
        )
        return [(row[0], row[1]) for row in cur.fetchall()]


def measure_contact(conn: psycopg.Connection, pairs, iterations: int, rnd: random.Random) -> list[float]:
    samples: list[float] = []
    with conn.cursor() as cur:
        for _ in range(iterations):
            org, contact = rnd.choice(pairs)
            started = time.perf_counter()
            cur.execute(CONTACT_SQL, {"org": org, "contact": contact})
            cur.fetchall()
            samples.append((time.perf_counter() - started) * 1000.0)
    return samples


def measure_event_name(conn: psycopg.Connection, pairs, iterations: int, rnd: random.Random) -> list[float]:
    samples: list[float] = []
    window_start = dt.datetime.fromisoformat("2026-11-16T00:00:00+00:00")
    with conn.cursor() as cur:
        for _ in range(iterations):
            org, name = rnd.choice(pairs)
            offset = rnd.randrange(WINDOW_DAYS)
            start = window_start + dt.timedelta(days=offset)
            end = start + dt.timedelta(days=1)
            params = {"org": org, "name": name, "start": start, "end": end}
            began = time.perf_counter()
            cur.execute(EVENT_COUNT_SQL, params)
            cur.fetchall()
            cur.execute(EVENT_PAGE_SQL, params)
            cur.fetchall()
            samples.append((time.perf_counter() - began) * 1000.0)
    return samples


def bench(conn: psycopg.Connection, iterations: int = 100, warmup: int = 10, seed: int = 7) -> dict:
    rnd = random.Random(seed)
    contacts = sample_contacts(conn)
    names = sample_event_names(conn)
    if not contacts or not names:
        raise RuntimeError("query benchmark needs stored events")
    measure_contact(conn, contacts, warmup, rnd)
    measure_event_name(conn, names, warmup, rnd)
    contact_samples = measure_contact(conn, contacts, iterations, rnd)
    event_samples = measure_event_name(conn, names, iterations, rnd)
    return {
        "iterations": iterations,
        "contact_distinct": len(contacts),
        "event_pairs": len(names),
        "contact": summarize(contact_samples),
        "event": summarize(event_samples),
    }


def round_trip_ms(conn: psycopg.Connection, samples: int = 100) -> dict:
    """Round-trip latency of a trivial query, P50 and P95, in milliseconds."""
    times: list[float] = []
    with conn.cursor() as cur:
        for _ in range(samples):
            started = time.perf_counter()
            cur.execute("SELECT 1")
            cur.fetchone()
            times.append((time.perf_counter() - started) * 1000.0)
    summary = summarize(times)
    return {"p50": summary["p50"], "p95": summary["p95"], "min": min(times), "max": max(times)}


def explain_queries(conn: psycopg.Connection, contacts, names) -> dict:
    out: dict[str, list[str]] = {}
    org, contact = contacts[0]
    with conn.cursor() as cur:
        cur.execute(
            "EXPLAIN (ANALYZE OFF, COSTS OFF) SELECT id, event_name, occurred_at, props FROM events "
            "WHERE org_id = '" + org + "'::uuid AND contact_id = '" + contact + "'::uuid "
            "AND deleted_at IS NULL ORDER BY occurred_at DESC LIMIT 50"
        )
        out["contact"] = [row[0] for row in cur.fetchall()]
    org, name = names[0]
    start = dt.datetime.fromisoformat("2026-11-16T00:00:00+00:00")
    with conn.cursor() as cur:
        cur.execute(
            "EXPLAIN (ANALYZE OFF, COSTS OFF) SELECT count(*) FROM events "
            "WHERE org_id = '" + org + "'::uuid AND event_name = '" + name + "' "
            "AND occurred_at >= '" + start.isoformat() + "'::timestamptz "
            "AND occurred_at < '" + (start + dt.timedelta(days=1)).isoformat() + "'::timestamptz "
            "AND deleted_at IS NULL"
        )
        out["event"] = [row[0] for row in cur.fetchall()]
    return out
