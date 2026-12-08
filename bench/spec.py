"""Spec guard: the measurement must run against a 4 vCPU / 8 GiB database.

The guard prefers hard evidence from the container runtime.  When Docker is not
reachable it accepts an explicit declaration from the environment, but marks it
as unverified: a run on a larger host would otherwise produce numbers that look
better than the target machine can deliver.

    python -m bench.spec
    python -m bench.spec --container pg16bench

Exit code 0 means the limits match 4 vCPU / 8 GiB; 1 means they do not, or no
evidence and no declaration were available.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import config

EXPECTED_CPUS = 4
EXPECTED_MEM_MB = 8192
EXPECTED_NANO_CPUS = 4_000_000_000
EXPECTED_MEM_BYTES = 8 * 1024 ** 3
DEFAULT_CONTAINER = "pg16bench"


def container_name(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    return os.environ.get("BENCH_CONTAINER", DEFAULT_CONTAINER).strip() or DEFAULT_CONTAINER


def docker_bin() -> str | None:
    raw = os.environ.get("BENCH_DOCKER_BIN", "docker").strip() or "docker"
    if os.path.sep in raw or "/" in raw:
        return raw if Path(raw).exists() else None
    return shutil.which(raw)


def inspect_container(name: str) -> tuple[dict | None, str]:
    """Return only the host limits and running state; never the raw inspect JSON."""
    binary = docker_bin()
    if not binary:
        return None, "docker_executable_not_found"
    try:
        proc = subprocess.run(
            [binary, "inspect", name],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, "docker_inspect_failed:" + type(exc).__name__
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()
        reason = tail[-1] if tail else "docker_inspect_exit_" + str(proc.returncode)
        if "No such object" in reason or "no such" in reason.lower():
            return None, "container_not_found"
        return None, "docker_inspect_failed"
    try:
        item = json.loads(proc.stdout)[0]
        host = item.get("HostConfig") or {}
        return {
            "name": str(item.get("Name", "/" + name)).lstrip("/"),
            "nano_cpus": int(host.get("NanoCpus") or 0),
            "memory": int(host.get("Memory") or 0),
            "running": bool((item.get("State") or {}).get("Running")),
        }, ""
    except (ValueError, TypeError, IndexError, KeyError):
        return None, "docker_inspect_unparseable"


def _env_spec() -> tuple[int, int]:
    def read(name: str) -> int:
        raw = os.environ.get(name, "").strip()
        return int(raw) if raw.isdigit() else 0

    return read("BENCH_DB_CPU_CORES"), read("BENCH_DB_MEM_MB")


def check_spec(container: str | None = None) -> tuple[bool, list[str]]:
    name = container_name(container)
    info, error = inspect_container(name)
    lines: list[str] = []
    if info is not None:
        cpus = info["nano_cpus"] / 1_000_000_000.0
        mem_mb = info["memory"] / 1048576.0
        ok = info["nano_cpus"] == EXPECTED_NANO_CPUS and info["memory"] == EXPECTED_MEM_BYTES
        lines.append(
            "spec_check source=docker container=" + info["name"]
            + " nano_cpus=" + str(info["nano_cpus"])
            + " memory_bytes=" + str(info["memory"])
            + " cpu_limit=" + format(cpus, ".1f")
            + " mem_limit_mb=" + format(mem_mb, ".0f")
            + " running=" + ("yes" if info["running"] else "no")
            + " result=" + ("pass" if ok else "fail")
        )
        if not ok:
            lines.append(
                "spec_check reason=container_limits_do_not_match_target"
                " expected=4.0cpu/8192MiB"
            )
        return ok, lines

    lines.append(
        "spec_check source=docker container=" + name + " result=unavailable reason=" + error
    )
    cores, mem_mb = _env_spec()
    if cores and mem_mb:
        ok = cores == EXPECTED_CPUS and mem_mb == EXPECTED_MEM_MB
        lines.append(
            "spec_check source=env declared_cpu=" + str(cores)
            + " declared_mem_mb=" + str(mem_mb)
            + " result=" + ("pass" if ok else "fail")
            + " warning=declared_by_env_without_container_evidence"
        )
        if not ok:
            lines.append(
                "spec_check reason=declared_spec_does_not_match_target expected=4/8192"
            )
        return ok, lines

    lines.append(
        "spec_check source=none result=fail reason=no_container_and_no_declared_spec"
    )
    lines.append(
        "spec_check hint=run python -m bench.provision, or export "
        "BENCH_DB_CPU_CORES=4 and BENCH_DB_MEM_MB=8192 for an unverified declaration"
    )
    return False, lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bench.spec", description="4 vCPU / 8 GiB spec guard")
    parser.add_argument("--container", default=None, help="container name, default from BENCH_CONTAINER")
    args = parser.parse_args(argv)
    ok, lines = check_spec(args.container)
    config.CHECKS_DIR.mkdir(parents=True, exist_ok=True)
    (config.CHECKS_DIR / "spec-check.log").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    for line in lines:
        print(line)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
