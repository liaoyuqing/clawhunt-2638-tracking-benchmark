"""Deterministic generator of fictional tracking events.

Every identifier, name, and property value is synthetic. Identical seeds
produce identical data so a rerun is comparable with an archived run.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import random
import uuid
from typing import Iterable, NamedTuple

from .config import BASE_DAY, WINDOW_DAYS

ORG_COUNT = 3
SITES_PER_ORG = 2
CONTACT_COUNT = 500

EVENT_NAMES = (
    "space.enter",
    "space.exit",
    "member.profile.view",
    "resource.card.open",
    "match.request.create",
    "match.request.accept",
    "knowledge.doc.read",
    "task.board.move",
    "miniapp.launch",
    "notice.read",
    "lead.visit.book",
    "search.query",
)

CHANNELS = ("miniapp", "web", "admin", "offline")

HOUR_WEIGHTS = (
    1, 1, 1, 1, 1, 1, 2, 4, 9, 14, 16, 14,
    11, 13, 16, 15, 12, 9, 6, 4, 3, 2, 2, 1,
)

CSV_HEADER_FIELDS = (
    "event_id",
    "org_id",
    "site_id",
    "contact_id",
    "event_name",
    "occurred_at",
    "props",
)


class Event(NamedTuple):
    event_id: str
    org_id: str
    site_id: str
    contact_id: str
    event_name: str
    occurred_at: dt.datetime
    props: dict


def stable_id(kind: str, index: int) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "bench2638/" + kind + "/" + str(index)))


ORG_IDS = tuple(stable_id("org", i) for i in range(ORG_COUNT))
SITE_IDS = tuple(stable_id("site", i) for i in range(ORG_COUNT * SITES_PER_ORG))
CONTACT_IDS = tuple(stable_id("contact", i) for i in range(CONTACT_COUNT))


def base_date() -> dt.date:
    return dt.date.fromisoformat(BASE_DAY)


def window_start() -> dt.datetime:
    return dt.datetime.combine(base_date(), dt.time(0, 0, 0), tzinfo=dt.timezone.utc)


def window_end() -> dt.datetime:
    return window_start() + dt.timedelta(days=WINDOW_DAYS)


def day_bounds(index: int) -> tuple[dt.datetime, dt.datetime]:
    start = window_start() + dt.timedelta(days=index)
    return start, start + dt.timedelta(days=1)


def generate(size: int, seed: int = 20261206) -> list[Event]:
    """Build size events spread over the 7-day fictional window."""
    if size <= 0:
        raise ValueError("size must be positive")
    rnd = random.Random(seed)
    start = window_start()
    events: list[Event] = []
    append = events.append
    for i in range(size):
        day = rnd.randrange(WINDOW_DAYS)
        hour = rnd.choices(range(24), weights=HOUR_WEIGHTS, k=1)[0]
        minute = rnd.randrange(60)
        second = rnd.randrange(60)
        occurred = start + dt.timedelta(days=day, hours=hour, minutes=minute, seconds=second)
        org_index = rnd.randrange(ORG_COUNT)
        props = {
            "channel": rnd.choice(CHANNELS),
            "page": "/m/" + str(rnd.randrange(1, 40)),
            "ref": "src-" + str(rnd.randrange(1, 9)),
        }
        uid = (0x26380000 << 96) | (i << 40) | rnd.getrandbits(40)
        append(
            Event(
                event_id=str(uuid.UUID(int=uid)),
                org_id=ORG_IDS[org_index],
                site_id=SITE_IDS[org_index * SITES_PER_ORG + rnd.randrange(SITES_PER_ORG)],
                contact_id=CONTACT_IDS[rnd.randrange(CONTACT_COUNT)],
                event_name=EVENT_NAMES[rnd.randrange(len(EVENT_NAMES))],
                occurred_at=occurred,
                props=props,
            )
        )
    return events


def as_json_events(events: Iterable[Event]) -> list[dict]:
    return [
        {
            "event_id": e.event_id,
            "org_id": e.org_id,
            "site_id": e.site_id,
            "contact_id": e.contact_id,
            "event_name": e.event_name,
            "occurred_at": e.occurred_at.isoformat(),
            "props": e.props,
        }
        for e in events
    ]


def json_batches(events: list[Event], batch_size: int) -> list[list[dict]]:
    rows = as_json_events(events)
    return [rows[i:i + batch_size] for i in range(0, len(rows), batch_size)]


def _write_row(writer: csv.writer, row: dict) -> None:
    writer.writerow(
        [
            row["event_id"],
            row["org_id"],
            row["site_id"],
            row["contact_id"],
            row["event_name"],
            row["occurred_at"],
            json.dumps(row["props"], separators=(",", ":"), ensure_ascii=True),
        ]
    )


def rows_to_csv(rows: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for row in rows:
        _write_row(writer, row)
    return buffer.getvalue()


def events_to_csv(events: Iterable[Event]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for event in events:
        _write_row(
            writer,
            {
                "event_id": event.event_id,
                "org_id": event.org_id,
                "site_id": event.site_id,
                "contact_id": event.contact_id,
                "event_name": event.event_name,
                "occurred_at": event.occurred_at.isoformat(),
                "props": event.props,
            },
        )
    return buffer.getvalue()


def csv_chunks(events: list[Event], rows_per_chunk: int = 25000) -> Iterable[str]:
    for index in range(0, len(events), rows_per_chunk):
        yield events_to_csv(events[index:index + rows_per_chunk])
