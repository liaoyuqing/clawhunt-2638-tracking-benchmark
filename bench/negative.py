"""Boundary and negative checks against the running ingest service.

Every case goes through the real HTTP surface or the real SQL path, and every
expectation is compared with what the database actually stores. Each case uses
its own contact so the rollup assertion cannot pick up another case's rows.
"""

from __future__ import annotations

import datetime as dt
import uuid

import httpx
import psycopg

from . import db, generator
from .server import BenchServer

NEG_ORG = str(uuid.uuid5(uuid.NAMESPACE_URL, "bench2638/negative/org"))
NEG_SITE = str(uuid.uuid5(uuid.NAMESPACE_URL, "bench2638/negative/site"))
DAY0_START = generator.window_start()
DAY0_END = DAY0_START + dt.timedelta(days=1)


def contact_for(tag: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "bench2638/negative/contact/" + tag))


def _event(event_id: str, contact: str, name: str, minute: int = 0) -> dict:
    return {
        "event_id": event_id,
        "org_id": NEG_ORG,
        "site_id": NEG_SITE,
        "contact_id": contact,
        "event_name": name,
        "occurred_at": (DAY0_START + dt.timedelta(minutes=minute)).isoformat(),
        "props": {"channel": "web", "page": "/m/1", "ref": "src-1"},
    }


def _count(conn: psycopg.Connection, name: str) -> int:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM events WHERE org_id = %s AND event_name = %s",
            (NEG_ORG, name),
        )
        return int(cur.fetchone()[0])


def _cleanup(conn: psycopg.Connection) -> None:
    with conn.cursor() as cur:
        cur.execute("DELETE FROM events WHERE org_id = %s", (NEG_ORG,))
        cur.execute("DELETE FROM daily_rollup WHERE org_id = %s", (NEG_ORG,))
    conn.commit()


async def run_negative(server: BenchServer, dsn: str, timeout: float = 120.0) -> list[dict]:
    cases: list[dict] = []
    base_url = server.base_url
    conn = db.connect(dsn)
    _cleanup(conn)

    async with httpx.AsyncClient(timeout=timeout) as client:
        empty = await client.post(base_url + "/v1/events/batch", json={"events": []})
        detail = empty.json().get("detail", {})
        code = detail.get("code") if isinstance(detail, dict) else None
        cases.append(
            {
                "id": "batch_empty",
                "expected": "HTTP 422 code=batch_empty",
                "actual": "HTTP " + str(empty.status_code) + " code=" + str(code),
                "pass": empty.status_code == 422 and code == "batch_empty",
            }
        )

        too_many = [_event("neg-bulk-" + str(i).zfill(8), contact_for("bulk"), "neg.bulk") for i in range(1001)]
        large = await client.post(base_url + "/v1/events/batch", json={"events": too_many})
        detail = large.json().get("detail", {})
        code = detail.get("code") if isinstance(detail, dict) else None
        cases.append(
            {
                "id": "batch_too_large",
                "expected": "HTTP 422 code=batch_too_large for 1001 items",
                "actual": "HTTP " + str(large.status_code) + " code=" + str(code),
                "pass": large.status_code == 422 and code == "batch_too_large",
            }
        )

        idem_contact = contact_for("idempotent")
        five = [_event("neg-dup-" + str(i).zfill(4), idem_contact, "neg.idempotent", minute=i) for i in range(5)]
        first = await client.post(base_url + "/v1/events/batch-sync", json={"events": five})
        second = await client.post(base_url + "/v1/events/batch-sync", json={"events": five})
        stored = _count(conn, "neg.idempotent")
        first_accepted = first.json().get("accepted")
        second_accepted = second.json().get("accepted")
        cases.append(
            {
                "id": "retry_idempotent",
                "expected": "first accepted=5, retry accepted=0, stored rows=5",
                "actual": "first accepted=" + str(first_accepted)
                + ", retry accepted=" + str(second_accepted)
                + ", stored rows=" + str(stored),
                "pass": first_accepted == 5 and second_accepted == 0 and stored == 5,
            }
        )

        inside_contact = contact_for("inside")
        inside = [
            _event("neg-inside-a", inside_contact, "neg.inside", minute=0),
            _event("neg-inside-a", inside_contact, "neg.inside", minute=0),
            _event("neg-inside-b", inside_contact, "neg.inside", minute=1),
        ]
        reply = await client.post(base_url + "/v1/events/batch", json={"events": inside})
        await server.drain()
        stored = _count(conn, "neg.inside")
        cases.append(
            {
                "id": "duplicate_in_batch",
                "expected": "accepted=2, duplicates_in_batch=1, stored rows=2",
                "actual": "accepted=" + str(reply.json().get("accepted"))
                + ", duplicates_in_batch=" + str(reply.json().get("duplicates_in_batch"))
                + ", stored rows=" + str(stored),
                "pass": reply.json().get("accepted") == 2
                and reply.json().get("duplicates_in_batch") == 1
                and stored == 2,
            }
        )

        soft_contact = contact_for("softdelete")
        soft = [_event("neg-soft-" + str(i).zfill(3), soft_contact, "neg.softdelete", minute=10 + i) for i in range(6)]
        await client.post(base_url + "/v1/events/batch", json={"events": soft})
        await server.drain()
        before = _count(conn, "neg.softdelete")

    with conn.cursor() as cur:
        cur.execute(
            "UPDATE events SET deleted_at = now() WHERE org_id = %s AND event_name = %s "
            "AND event_id IN ('neg-soft-000', 'neg-soft-001')",
            (NEG_ORG, "neg.softdelete"),
        )
    conn.commit()

    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM events WHERE org_id = %s AND contact_id = %s "
            "AND deleted_at IS NULL",
            (NEG_ORG, soft_contact),
        )
        visible = int(cur.fetchone()[0])

    rollup = db.run_rollup(conn, DAY0_START, DAY0_END)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT coalesce(sum(event_count), 0) FROM daily_rollup "
            "WHERE org_id = %s AND contact_id = %s",
            (NEG_ORG, soft_contact),
        )
        rolled = int(cur.fetchone()[0])

    cases.append(
        {
            "id": "soft_delete_visible_rows",
            "expected": "6 stored, 2 soft-deleted, 4 visible through the API query",
            "actual": "stored=" + str(before) + ", visible=" + str(visible),
            "pass": before == 6 and visible == 4,
        }
    )
    cases.append(
        {
            "id": "soft_delete_rollup",
            "expected": "daily rollup counts 4 events for the soft-deleted contact",
            "actual": "rollup event_count sum=" + str(rolled)
            + ", rollup rows written=" + str(rollup["rows"]),
            "pass": rolled == 4,
        }
    )

    _cleanup(conn)
    conn.close()
    return cases
