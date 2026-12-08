"""One command to reproduce the whole benchmark, from measurement to screenshots.

    python -m bench.all

The pipeline runs, in order: the three-size measurement (which also exercises
the six negative cases inside bench.run), report rendering, the report/log
consistency check, the unit tests, a second isolated run of the six negative
cases, and finally the screenshots. A failed screenshot is a warning, not a
failure, because a headless browser is not required for the benchmark itself.
Every step exit code and its key output lines are written to
docs/checks/run-all.log. Any required step failing makes the whole command
exit non-zero.
"""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
from pathlib import Path

from . import config

ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = config.CHECKS_DIR / "run-all.log"

STEPS = [
    ("bench.run", [sys.executable, "-m", "bench.run", "--sizes", "10000,100000,500000"], True),
    ("bench.render", [sys.executable, "-m", "bench.render"], True),
    ("bench.verify", [sys.executable, "-m", "bench.verify"], True),
    ("pytest", [sys.executable, "-m", "pytest", "-q", "tests"], True),
    ("negative", [sys.executable, "-m", "bench.run", "--negative-only"], True),
    ("screenshots", [sys.executable, "scripts/make_screenshots.py"], False),
]


def _redact(text: str) -> str:
    out = text
    for key in ("DATABASE_URL", "BENCH_DB_PASSWORD"):
        secret = os.environ.get(key, "")
        if secret and len(secret) > 6:
            out = out.replace(secret, "<database-url>")
    return out


def _write(log, text: str) -> None:
    log.write(text + "\n")
    log.flush()
    print(text, flush=True)


def _run_step(index: int, name: str, cmd: list[str], required: bool, log) -> tuple[str, int]:
    _write(log, "")
    _write(log, "[" + str(index) + "/" + str(len(STEPS)) + "] " + name + " :: " + " ".join(cmd))
    started = dt.datetime.now(dt.timezone.utc)
    try:
        proc = subprocess.run(
            cmd,
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=dict(os.environ, PYTHONIOENCODING="utf-8"),
            timeout=3600,
        )
        rc = proc.returncode
        stdout = _redact(proc.stdout or "")
        stderr = _redact(proc.stderr or "")
    except subprocess.TimeoutExpired:
        rc = 124
        stdout = ""
        stderr = "timed out after 3600 s"
    except OSError as exc:
        rc = 127
        stdout = ""
        stderr = "could not start: " + str(exc)

    if stdout.strip():
        for line in stdout.rstrip().splitlines():
            _write(log, "  " + line)
    if stderr.strip():
        _write(log, "  [stderr]")
        for line in stderr.rstrip().splitlines():
            _write(log, "  " + line)

    status = "PASS" if rc == 0 else ("WARN" if not required else "FAIL")
    seconds = (dt.datetime.now(dt.timezone.utc) - started).total_seconds()
    _write(log, "[" + str(index) + "/" + str(len(STEPS)) + "] " + name
           + " EXIT=" + str(rc) + " status=" + status
           + " seconds=" + format(seconds, ".1f"))
    return status, rc


def main() -> int:
    config.CHECKS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows: list[tuple[str, str, int]] = []
    failed = False
    skipped = False
    with LOG_PATH.open("w", encoding="utf-8", newline="\n") as log:
        _write(log, "===== bench.all started_at=" + stamp + " =====")
        for index, (name, cmd, required) in enumerate(STEPS, start=1):
            if skipped:
                _write(log, "[" + str(index) + "/" + str(len(STEPS)) + "] " + name + " SKIPPED after failure")
                rows.append((name, "SKIPPED", -1))
                continue
            status, rc = _run_step(index, name, cmd, required, log)
            rows.append((name, status, rc))
            if rc != 0 and required:
                failed = True
                skipped = True
        _write(log, "")
        _write(log, "===== summary =====")
        for name, status, rc in rows:
            _write(log, format(name, "<14") + " " + status + ("" if rc < 0 else " EXIT=" + str(rc)))
        _write(log, "run-all: " + ("FAIL" if failed else "PASS"))
        _write(log, "log: docs/checks/run-all.log")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())