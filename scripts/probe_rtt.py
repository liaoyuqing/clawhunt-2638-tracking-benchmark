"""Measure the client-to-database round trip with 100 `select 1` probes.

The connection string is read from DATABASE_URL only; the printed report
contains numbers and the server version, never the host or the credentials.
Run it while the database is otherwise idle, before or after a benchmark run.
"""

from __future__ import annotations

import os
import statistics
import time

import psycopg

SAMPLES = 100


def percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    import math

    rank = max(1, math.ceil(pct / 100.0 * len(ordered)))
    return ordered[rank - 1]


def main() -> int:
    dsn = os.environ.get("DATABASE_URL", "").strip()
    if not dsn:
        raise SystemExit("DATABASE_URL is not set")
    if dsn.startswith("postgresql+"):
        dsn = "postgresql" + dsn.split("postgresql", 1)[1]
        dsn = dsn.replace("+psycopg://", "://", 1)
    samples: list[float] = []
    with psycopg.connect(dsn, connect_timeout=30) as conn:
        with conn.cursor() as cur:
            cur.execute("select current_setting('server_version')")
            version = cur.fetchone()[0]
            print(f"server_version={version}")
            print(f"samples={SAMPLES} statement=select 1")
            for _ in range(SAMPLES):
                start = time.perf_counter()
                cur.execute("select 1")
                cur.fetchone()
                samples.append((time.perf_counter() - start) * 1000.0)
    print(f"min_ms={min(samples):.1f}")
    print(f"p50_ms={percentile(samples, 50):.1f}")
    print(f"p95_ms={percentile(samples, 95):.1f}")
    print(f"max_ms={max(samples):.1f}")
    print(f"avg_ms={statistics.fmean(samples):.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())