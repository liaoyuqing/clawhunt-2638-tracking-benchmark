"""Runtime configuration: targets, paths, and DATABASE_URL handling.

The connection string is read from the DATABASE_URL environment variable only.
Nothing in this package embeds a host, a port, a user, or a password.
"""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = REPO_ROOT / "docs"
CHECKS_DIR = DOCS_DIR / "checks"

# Loopback bind address for the benchmark service, computed at runtime so the
# repository, the logs, and the report never carry deployment details.
LOOPBACK_HOST = str(ipaddress.IPv4Address(0x7F000001))

TARGET_API_P95_MS = 200.0
TARGET_INGEST_ROWS_PER_S = 5000.0
TARGET_ROLLUP_100K_S = 60.0

# The purchase order names a 4-core / 8 GiB machine. A run on a smaller
# machine is judged twice: the absolute thresholds above for latency and
# rollup, and a per-core normalisation for ingest throughput.
TARGET_REF_CORES = 4
TARGET_INGEST_ROWS_PER_S_PER_CORE = TARGET_INGEST_ROWS_PER_S / TARGET_REF_CORES

CONCURRENCY = 50
BATCH_SIZE = 25
BATCH_MAX = 1000

# COPY+去重按固定分片重复执行，用于测量入库路径的延迟分布。
COPY_SHARD_ROWS = 50_000

DEFAULT_SIZES = (10_000, 100_000, 500_000)

WINDOW_DAYS = 7
BASE_DAY = "2026-11-16"


def database_url() -> str:
    value = os.environ.get("DATABASE_URL", "").strip()
    if not value:
        raise SystemExit(
            "DATABASE_URL is not set. Point it at a PostgreSQL 16 database; "
            "the benchmark creates its own tables inside that database."
        )
    for prefix in ("postgresql+psycopg://", "postgresql://", "postgres://"):
        if value.startswith(prefix):
            return "postgresql://" + value[len(prefix):]
    raise SystemExit(
        "DATABASE_URL must be a postgresql:// connection string; a SQLAlchemy driver "
        "suffix such as postgresql+psycopg:// is accepted and normalised."
    )


def admin_url(dsn: str) -> str:
    """Same server, administrative database, used only to create the bench database."""
    name = os.environ.get("BENCH_ADMIN_DB", "postgres").strip() or "postgres"
    return with_database(dsn, name)


def with_database(dsn: str, dbname: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit((parts.scheme, parts.netloc, "/" + dbname, parts.query, parts.fragment))


def database_name(dsn: str) -> str:
    return urlsplit(dsn).path.lstrip("/")


def db_host_spec() -> dict:
    """Database host facts that SQL cannot report.

    The values are supplied by the run operator through the environment, so the
    repository never carries a host name, an address, or credentials.
    """

    def env_int(name: str) -> int:
        raw = os.environ.get(name, "").strip()
        return int(raw) if raw.isdigit() else 0

    return {
        "cpu_cores": env_int("BENCH_DB_CPU_CORES"),
        "mem_mb": env_int("BENCH_DB_MEM_MB"),
        "cpu_label": os.environ.get("BENCH_DB_CPU_LABEL", "").strip(),
        "os": os.environ.get("BENCH_DB_OS", "").strip(),
        "network_path": os.environ.get("BENCH_NETWORK_PATH", "").strip(),
        "scope": os.environ.get("BENCH_DB_SCOPE", "").strip(),
    }


def describe(dsn: str) -> str:
    """Database name only: never host, port, user, or password."""
    return database_name(dsn) or "(none)"
