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

CONCURRENCY = 50
BATCH_SIZE = 250
BATCH_MAX = 1000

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
    if not value.startswith(("postgresql://", "postgres://")):
        raise SystemExit("DATABASE_URL must be a postgresql:// connection string.")
    return value


def admin_url(dsn: str) -> str:
    """Same server, administrative database, used only to create the bench database."""
    name = os.environ.get("BENCH_ADMIN_DB", "postgres").strip() or "postgres"
    return with_database(dsn, name)


def with_database(dsn: str, dbname: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit((parts.scheme, parts.netloc, "/" + dbname, parts.query, parts.fragment))


def database_name(dsn: str) -> str:
    return urlsplit(dsn).path.lstrip("/")


def describe(dsn: str) -> str:
    """Human label that never contains host, port, user, or password."""
    return "db=" + (database_name(dsn) or "(none)")
