"""Unit tests for the generator, statistics, CSV encoding, and batch limits."""

from __future__ import annotations

import csv
import datetime as dt
import io
import json

from fastapi.testclient import TestClient

from bench import generator, stats
from bench.api import create_app
from bench.config import BATCH_MAX


def test_generate_is_deterministic_and_unique():
    first = generator.generate(2000, seed=42)
    second = generator.generate(2000, seed=42)
    assert len(first) == 2000
    assert [event.event_id for event in first] == [event.event_id for event in second]
    assert len({event.event_id for event in first}) == 2000
    assert [event.occurred_at for event in first] == [event.occurred_at for event in second]


def test_generated_values_stay_inside_fictional_dimensions():
    events = generator.generate(5000, seed=7)
    names = set(generator.EVENT_NAMES)
    orgs = set(generator.ORG_IDS)
    contacts = set(generator.CONTACT_IDS)
    start = generator.window_start()
    end = generator.window_end()
    for event in events:
        assert event.org_id in orgs
        assert event.contact_id in contacts
        assert event.event_name in names
        assert start <= event.occurred_at < end
        assert event.occurred_at.tzinfo is not None
        assert set(event.props) == {"channel", "page", "ref"}


def test_generated_events_cover_every_day_of_the_window():
    events = generator.generate(20000, seed=11)
    days = {(event.occurred_at - generator.window_start()).days for event in events}
    assert days == set(range(generator.WINDOW_DAYS))


def test_csv_round_trip_keeps_props_intact():
    rows = [
        {
            "event_id": "evt-0001",
            "org_id": generator.ORG_IDS[0],
            "site_id": generator.SITE_IDS[0],
            "contact_id": generator.CONTACT_IDS[0],
            "event_name": "space.enter",
            "occurred_at": generator.window_start().isoformat(),
            "props": {"channel": "web", "page": "/m/1,2", "ref": 'a"b'},
        }
    ]
    text = generator.rows_to_csv(rows)
    parsed = list(csv.reader(io.StringIO(text)))
    assert len(parsed) == 1
    assert parsed[0][0] == "evt-0001"
    assert json.loads(parsed[0][6]) == rows[0]["props"]
    assert dt.datetime.fromisoformat(parsed[0][5]) == generator.window_start()


def test_percentile_matches_nearest_rank():
    values = list(range(1, 101))
    assert stats.percentile(values, 50) == 50
    assert stats.percentile(values, 95) == 95
    assert stats.percentile(values, 100) == 100
    assert stats.percentile([7.5], 95) == 7.5
    summary = stats.summarize(values)
    assert summary["n"] == 100
    assert summary["min"] == 1
    assert summary["max"] == 100


def _event(index: int) -> dict:
    return {
        "event_id": "unit-" + str(index).zfill(6),
        "org_id": generator.ORG_IDS[0],
        "site_id": generator.SITE_IDS[0],
        "contact_id": generator.CONTACT_IDS[0],
        "event_name": "space.enter",
        "occurred_at": generator.window_start().isoformat(),
        "props": {"channel": "web"},
    }


def test_empty_batch_is_rejected_with_code():
    client = TestClient(create_app(None))
    response = client.post("/v1/events/batch", json={"events": []})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "batch_empty"


def test_oversized_batch_is_rejected_with_code():
    client = TestClient(create_app(None))
    payload = {"events": [_event(index) for index in range(BATCH_MAX + 1)]}
    response = client.post("/v1/events/batch", json=payload)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "batch_too_large"


def test_batch_at_limit_passes_validation():
    client = TestClient(create_app(None))
    payload = {"events": [_event(index) for index in range(BATCH_MAX)]}
    response = client.post("/v1/events/batch", json=payload)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "pipeline_disabled"


def test_duplicate_event_ids_collapse_inside_one_batch():
    from bench.api import BatchIn, _unique_rows

    payload = BatchIn.model_validate({"events": [_event(1), _event(1), _event(2)]})
    rows, duplicates = _unique_rows(payload)
    assert len(rows) == 2
    assert duplicates == 1
