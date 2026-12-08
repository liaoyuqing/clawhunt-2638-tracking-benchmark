"""Provision the 4 vCPU / 8 GiB PostgreSQL 16 container used by the benchmark.

    python -m bench.provision

The command is idempotent: an existing container is reused after its cgroup
limits are checked; a missing one is created from the official image.  It then
waits for pg_isready, records fresh evidence in docs/checks/container-spec.log,
and prints a DATABASE_URL template with placeholders.  The real password, host,
and port never enter the repository or the log.

If Docker is unavailable the command exits non-zero and prints manual steps; it
never silently falls back to an unconstrained database.
"""

from __future__ import annotations

import datetime as dt
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

import psutil

from . import config, spec

CONTAINER = spec.container_name()
IMAGE = os.environ.get("BENCH_PG_IMAGE", "postgres:16")
PGDATA = "/var/lib/postgresql/data"
LOG_PATH = config.CHECKS_DIR / "container-spec.log"

PG_ARGS = [
    "postgres",
    "-c", "shared_buffers=2GB",
    "-c", "max_connections=200",
    "-c", "effective_cache_size=5GB",
    "-c", "maintenance_work_mem=512MB",
    "-c", "work_mem=16MB",
    "-c", "max_wal_size=8GB",
    "-c", "checkpoint_timeout=15min",
]


def _run(cmd: list[str], env: dict | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
    )


def _docker(args: list[str], env: dict | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    binary = spec.docker_bin()
    if not binary:
        raise FileNotFoundError("docker executable not found")
    return _run([binary] + args, env=env, timeout=timeout)


def _published_port(name: str) -> int:
    try:
        proc = _docker(["inspect", name], timeout=30)
        if proc.returncode != 0:
            return 0
        import json

        item = json.loads(proc.stdout)[0]
        bindings = ((item.get("NetworkSettings") or {}).get("Ports") or {}).get("5432/tcp") or []
        for binding in bindings:
            raw = str((binding or {}).get("HostPort", ""))
            if raw.isdigit():
                return int(raw)
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        pass
    return 0


def _wait_ready(name: str, timeout_s: int = 120) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            proc = _docker(
                ["exec", name, "pg_isready", "-U", "postgres", "-d", "loadbench"],
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        if proc.returncode == 0:
            return True
        time.sleep(2)
    return False


def _cgroup_limits(name: str) -> tuple[str, str]:
    try:
        proc = _docker(
            ["exec", name, "sh", "-c", "cat /sys/fs/cgroup/cpu.max; cat /sys/fs/cgroup/memory.max"],
            timeout=30,
        )
        if proc.returncode == 0:
            values = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
            if len(values) >= 2:
                return values[0], values[1]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "unknown", "unknown"


def _pg_facts() -> tuple[list[str], str]:
    dsn = os.environ.get("DATABASE_URL", "").strip()
    if not dsn:
        return [], "skipped: DATABASE_URL is not set"
    try:
        import psycopg

        url = dsn.replace("postgresql+psycopg://", "postgresql://", 1)
        with psycopg.connect(url, connect_timeout=10) as conn:
            with conn.cursor() as cur:
                cur.execute("select version()")
                version = str(cur.fetchone()[0])
                names = [
                    "shared_buffers", "max_connections", "effective_cache_size",
                    "maintenance_work_mem", "work_mem", "max_wal_size",
                    "checkpoint_timeout", "listen_addresses",
                ]
                cur.execute(
                    "select name, setting, unit from pg_settings where name = any(%s) order by name",
                    (names,),
                )
                rows = cur.fetchall()
                cur.execute("select datname from pg_database where not datistemplate order by 1")
                databases = [str(row[0]) for row in cur.fetchall()]
        lines = ["version(): " + version]
        for name, setting, unit in rows:
            if unit == "8kB":
                rendered = str(int(setting) * 8) + " kB"
            elif unit:
                rendered = str(setting) + " " + str(unit)
            else:
                rendered = str(setting)
            lines.append("  " + str(name) + " = " + rendered)
        lines.append("databases: " + ", ".join(databases))
        return lines, ""
    except Exception as exc:  # noqa: BLE001 - report the class only, never the DSN
        return [], "skipped: database query failed (" + type(exc).__name__ + ")"


def _write_evidence(info: dict, action: str, ready: bool, cpu_max: str, mem_max: str,
                    pg_lines: list[str], pg_note: str) -> None:
    host_cpu = platform.processor() or platform.machine()
    lines = [
        "# 数据库实例规格取证（容器 cgroup 限额）",
        "",
        "generated_at: " + dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "host: " + host_cpu + " / " + str(psutil.cpu_count(logical=True) or 0)
        + " logical processors / " + format(psutil.virtual_memory().total / (1024.0 ** 3), ".1f") + " GiB RAM",
        "",
        "## docker inspect（限额来自 HostConfig，而非容器内 nproc）",
        "docker inspect " + info["name"] + " --format '{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}'",
        " -> " + str(info["nano_cpus"]) + " " + str(info["memory"]),
        "",
        "## 容器内 cgroup v2 实际限额",
        "cat /sys/fs/cgroup/cpu.max  -> " + cpu_max,
        "cat /sys/fs/cgroup/memory.max -> " + mem_max,
        "",
        "## 容器视角与有效限额的差异（正常现象）",
        "容器内 nproc 与 /proc/meminfo 是宿主内核视图，不受 cgroup 限额影响；",
        "本基准实际可用的 CPU/内存上限以上面的 cpu.max 与 memory.max 为准。",
        "",
        "## 就绪检查",
        "docker exec " + info["name"] + " pg_isready -U postgres -d loadbench -> "
        + ("accepting connections" if ready else "not ready"),
        "action: " + action,
        "",
        "## PostgreSQL 版本与关键 pg_settings 实际取值",
    ]
    if pg_lines:
        lines.extend(pg_lines)
    else:
        lines.append(pg_note)
    lines.append("")
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def main() -> int:
    if not spec.docker_bin():
        print("provision: docker executable not found; no container was created.")
        print(
            "provision: start PostgreSQL 16 manually with a 4 vCPU / 8 GiB limit, "
            "export DATABASE_URL, then run python -m bench.all. The spec guard will "
            "require BENCH_DB_CPU_CORES=4 and BENCH_DB_MEM_MB=8192 and print an unverified WARN."
        )
        return 2

    info, error = spec.inspect_container(CONTAINER)
    action = "reused"
    if info is None:
        if error != "container_not_found":
            print("provision: cannot inspect container " + CONTAINER + " reason=" + error)
            return 1
        port_raw = os.environ.get("BENCH_DB_PORT", "").strip()
        password = os.environ.get("BENCH_PG_PASSWORD", "")
        if not port_raw.isdigit() or not (1 <= int(port_raw) <= 65535):
            print("provision: BENCH_DB_PORT is required when creating the container (e.g. 15432).")
            return 2
        if not password:
            print("provision: BENCH_PG_PASSWORD is required when creating the container.")
            return 2
        child_env = dict(os.environ)
        child_env["POSTGRES_PASSWORD"] = password
        cmd = [
            spec.docker_bin() or "docker", "run", "-d", "--name", CONTAINER,
            "--cpus=" + str(spec.EXPECTED_CPUS), "--memory=8g",
            "-e", "POSTGRES_PASSWORD", "-e", "POSTGRES_DB=loadbench",
            "-p", config.LOOPBACK_HOST + ":" + port_raw + ":5432",
            IMAGE,
        ] + PG_ARGS
        try:
            proc = _run(cmd, env=child_env, timeout=300)
        except (OSError, subprocess.TimeoutExpired) as exc:
            print("provision: docker run failed (" + type(exc).__name__ + ")")
            return 1
        if proc.returncode != 0:
            tail = (proc.stderr or "").strip().splitlines()
            print("provision: docker run failed: " + (tail[-1] if tail else "exit " + str(proc.returncode)))
            return 1
        action = "created"
        info, error = spec.inspect_container(CONTAINER)
        if info is None:
            print("provision: container was created but cannot be inspected reason=" + error)
            return 1
    elif not info["running"]:
        try:
            proc = _docker(["start", CONTAINER], timeout=120)
        except (OSError, subprocess.TimeoutExpired) as exc:
            print("provision: docker start failed (" + type(exc).__name__ + ")")
            return 1
        if proc.returncode != 0:
            print("provision: docker start failed with exit " + str(proc.returncode))
            return 1
        action = "started"
        info, error = spec.inspect_container(CONTAINER)
        if info is None:
            print("provision: container cannot be inspected after start reason=" + error)
            return 1

    ok = (info["nano_cpus"] == spec.EXPECTED_NANO_CPUS and info["memory"] == spec.EXPECTED_MEM_BYTES)
    print(
        "provision: container=" + info["name"] + " action=" + action
        + " nano_cpus=" + str(info["nano_cpus"]) + " memory_bytes=" + str(info["memory"])
        + " limits=" + ("ok" if ok else "mismatch")
    )
    if not ok:
        print("provision: result=fail reason=container_limits_do_not_match_target expected=4000000000/8589934592")
        return 1

    if not _wait_ready(CONTAINER):
        print("provision: result=fail reason=pg_isready_timeout")
        return 1
    cpu_max, mem_max = _cgroup_limits(CONTAINER)
    pg_lines, pg_note = _pg_facts()
    _write_evidence(info, action, True, cpu_max, mem_max, pg_lines, pg_note)

    print("provision: cgroup_cpu_max=" + cpu_max + " cgroup_memory_max=" + mem_max)
    print("provision: ready=yes database=loadbench published_port=<port>")
    print("provision: real_port_command=docker port " + CONTAINER + " 5432/tcp")
    print("provision: database_url_template=postgresql://postgres:<password>@<host>:<port>/loadbench")
    print("provision: evidence=docs/checks/container-spec.log")
    print("provision: next=export DATABASE_URL with the real values, then python -m bench.all")
    return 0


if __name__ == "__main__":
    sys.exit(main())
