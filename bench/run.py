"""One-command benchmark runner.

    python -m bench.run --sizes 10000,100000,500000

The runner needs DATABASE_URL (PostgreSQL 16) and writes, for each size, a
log under docs/checks/, then renders docs/bench-report.md and
docs/bench-report.html from the same numbers.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import platform
import sys
import time
from pathlib import Path

import psutil

from . import config, db, generator, negative, queries, report
from .loader import run_load
from .server import BenchServer
from .stats import summarize


def utc_stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Logger:
    """Writes one log file and echoes the same lines to stdout."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.handle = path.open("w", encoding="utf-8", newline="\n")
        self.lines: list[str] = []
        self._secrets = [os.environ.get("DATABASE_URL", ""), os.environ.get("BENCH_DB_PASSWORD", "")]

    def _redact(self, text: str) -> str:
        out = text
        for secret in self._secrets:
            if secret and len(secret) > 6:
                out = out.replace(secret, "<database-url>")
        return out

    def log(self, message: str) -> None:
        line = "[" + utc_stamp() + "] " + self._redact(message)
        self.handle.write(line + "\n")
        self.handle.flush()
        self.lines.append(line)
        print(line)

    def metric(self, key: str, value, digits: int = 1) -> None:
        self.log("metric " + key + "=" + report.fmt(value, digits))

    def check(self, name: str, ok: bool, detail: str) -> None:
        self.log("check " + name + "=" + ("pass" if ok else "fail") + " (" + detail + ")")

    def close(self) -> None:
        self.handle.close()


def cpu_label() -> str:
    if platform.system() == "Windows":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                return str(value).strip()
        except Exception:
            return platform.processor() or platform.machine()
    return platform.processor() or platform.machine()


def collect_env(dsn: str, conn) -> dict:
    facts = db.server_facts(conn)
    rtt = queries.round_trip_ms(conn)
    spec = config.db_host_spec()
    no_evidence = "未取证（无 docs/checks/provision.json，且未设置 "
    return {
        "db_cpu_cores": spec["cpu_cores"],
        "db_mem_mb": spec["mem_mb"],
        "db_cpu_label": spec["cpu_label"] or no_evidence + "BENCH_DB_CPU_LABEL）",
        "db_os": spec["os"] or no_evidence + "BENCH_DB_OS）",
        "network_path": spec["network_path"] or no_evidence + "BENCH_NETWORK_PATH）",
        "db_scope": spec["scope"] or no_evidence + "BENCH_DB_SCOPE；容器场景应先运行 provision）",
        "db_rtt_p50_ms": rtt["p50"],
        "db_rtt_p95_ms": rtt["p95"],
        "db_rtt_samples": 100,
        "cpu_label": cpu_label(),
        "physical_cores": psutil.cpu_count(logical=False) or 0,
        "logical_cores": psutil.cpu_count(logical=True) or 0,
        "ram_gb": round(psutil.virtual_memory().total / (1024.0 ** 3), 1),
        "os": platform.platform(),
        "python": platform.python_version(),
        "pg_version": facts["pg_version"],
        "shared_buffers": facts["shared_buffers"],
        "max_connections": facts["max_connections"],
        "db_location": spec["location"] or no_evidence + "BENCH_DB_LOCATION）",
        "db_fact_source": spec["source"],
        "db_rtt_ms": rtt["p50"],
        "db_name": config.database_name(dsn),
    }


def batch_size_for(size: int) -> int:
    raw = max(25, min(config.BATCH_SIZE, size // 400))
    return max(25, (raw // 25) * 25)


async def run_size(size: int, dsn: str, api_batch: int | None = None, log_tag: str = "",
             api_only: bool = False) -> dict:
    log_name = ("tune-" + log_tag + "-" + str(size) + ".log") if log_tag else ("bench-" + str(size) + ".log")
    log = Logger(config.CHECKS_DIR / log_name)
    metrics: dict = {}
    started = time.perf_counter()
    log.log("===== size=" + str(size) + " =====")
    events = generator.generate(size)
    log.log("phase=generate rows=" + str(len(events)) + " seconds=" + report.fmt(time.perf_counter() - started, 2))

    conn = db.connect(dsn)
    db.reset_schema(conn)
    log.log("phase=schema tables=events,daily_rollup partitions=" + str(len(db.partition_ddl())))
    conn.close()

    batch_size = api_batch if api_batch else batch_size_for(size)
    payloads = generator.json_batches(events, batch_size)
    metrics["api_batch_size"] = batch_size

    server = BenchServer()
    server.start()
    log.log(
        "phase=api_ingest endpoint=/v1/events/batch concurrency=" + str(config.CONCURRENCY)
        + " batch=" + str(batch_size) + " requests=" + str(len(payloads))
        + " service=child_process"
    )
    log.metric("api_batch_size", batch_size, 0)
    load = await run_load(server.base_url, payloads, config.CONCURRENCY)
    latency = summarize(load["latencies_ms"])
    drained = await server.drain()
    server.stop()

    accept_events = metrics["api_requests"] = load["requests"]
    total_accepted = load["accepted"]
    metrics["api_accept_rps"] = load["requests"] / load["elapsed_s"]
    metrics["api_accept_events_per_s"] = total_accepted / load["elapsed_s"]
    metrics["api_p50_ms"] = latency["p50"]
    metrics["api_p95_ms"] = latency["p95"]
    metrics["api_p99_ms"] = latency["p99"]
    metrics["api_errors"] = len(load["errors"])
    metrics["api_drain_s"] = drained["drained_seconds"]
    metrics["api_e2e_events_per_s"] = total_accepted / (load["elapsed_s"] + drained["drained_seconds"])
    metrics["api_flushes"] = drained["flushes"]
    metrics["api_flush_avg_ms"] = (
        1000.0 * drained["flush_seconds"] / drained["flushes"] if drained["flushes"] else 0.0
    )
    metrics["api_flush_rows_avg"] = (
        drained["flushed_rows"] / drained["flushes"] if drained["flushes"] else 0.0
    )
    metrics["api_stored_rows"] = drained["inserted_rows"]
    metrics["api_pipeline_errors"] = drained["errors"]

    log.metric("api_requests", accept_events, 0)
    log.metric("api_accept_rps", metrics["api_accept_rps"], 1)
    log.metric("api_accept_events_per_s", metrics["api_accept_events_per_s"], 0)
    log.metric("api_p50_ms", metrics["api_p50_ms"], 1)
    log.metric("api_p95_ms", metrics["api_p95_ms"], 1)
    log.metric("api_p99_ms", metrics["api_p99_ms"], 1)
    log.metric("api_errors", metrics["api_errors"], 0)
    log.metric("api_drain_s", metrics["api_drain_s"], 2)
    log.metric("api_e2e_events_per_s", metrics["api_e2e_events_per_s"], 0)
    log.metric("api_flushes", metrics["api_flushes"], 0)
    log.metric("api_flush_avg_ms", metrics["api_flush_avg_ms"], 1)
    log.metric("api_flush_rows_avg", metrics["api_flush_rows_avg"], 0)
    log.metric("api_pipeline_errors", metrics["api_pipeline_errors"], 0)
    if load["errors"]:
        log.log("api_error_sample=" + load["errors"][0])
    if drained["error_sample"]:
        log.log("pipeline_error_sample=" + str(drained["error_sample"][0]))

    conn = db.connect(dsn)
    stored = db.count_events(conn)
    metrics["rows_stored"] = stored
    log.metric("rows_stored", stored, 0)
    log.check("api_rows_match", stored == size, str(stored) + " stored vs " + str(size) + " sent")

    log.check(
        "api_p95_target",
        metrics["api_p95_ms"] < config.TARGET_API_P95_MS,
        report.fmt(metrics["api_p95_ms"], 1) + " ms vs " + report.fmt(config.TARGET_API_P95_MS, 0) + " ms",
    )
    if api_only:
        log.log("phase=api_only rows=" + str(stored) + " batch=" + str(batch_size) + " server=child_process")
        log.log("===== size=" + str(size) + " done in " + report.fmt(time.perf_counter() - started, 2) + " s =====")
        conn.close()
        log.close()
        return {
            "size": size,
            "metrics": metrics,
            "pruning": {"rollup": [], "contact": [], "event": []},
            "log_lines": len(log.lines),
        }

    db.truncate_events(conn)
    sync_rows = min(size, 25000)
    sync_payloads = generator.json_batches(events[:sync_rows], config.BATCH_SIZE)
    sync_server = BenchServer()
    sync_server.start()
    log.log(
        "phase=api_ingest_sync endpoint=/v1/events/batch-sync concurrency=" + str(config.CONCURRENCY)
        + " sample_rows=" + str(sync_rows) + " batch=" + str(config.BATCH_SIZE)
        + " requests=" + str(len(sync_payloads))
    )
    sync_load = await run_load(sync_server.base_url, sync_payloads, config.CONCURRENCY, path="/v1/events/batch-sync")
    sync_latency = summarize(sync_load["latencies_ms"])
    sync_server.stop()
    metrics["sync_requests"] = sync_load["requests"]
    metrics["sync_sample_rows"] = sync_rows
    metrics["sync_rps"] = sync_load["requests"] / sync_load["elapsed_s"]
    metrics["sync_p50_ms"] = sync_latency["p50"]
    metrics["sync_p95_ms"] = sync_latency["p95"]
    metrics["sync_errors"] = len(sync_load["errors"])
    log.metric("sync_requests", metrics["sync_requests"], 0)
    log.metric("sync_rps", metrics["sync_rps"], 1)
    log.metric("sync_p50_ms", metrics["sync_p50_ms"], 1)
    log.metric("sync_p95_ms", metrics["sync_p95_ms"], 1)
    log.metric("sync_errors", metrics["sync_errors"], 0)
    sync_stored = db.count_events(conn)
    log.metric("rows_stored_after_sync", sync_stored, 0)
    log.check(
        "sync_rows_match",
        sync_stored == sync_rows,
        str(sync_stored) + " stored vs " + str(sync_rows) + " sampled",
    )
    if sync_load["errors"]:
        log.log("sync_error_sample=" + sync_load["errors"][0])

    db.truncate_events(conn)
    log.log("phase=copy_direct rows=" + str(size))
    counter = {"bytes": 0}
    direct_chunks = []
    for chunk in generator.csv_chunks(events):
        counter["bytes"] += len(chunk.encode("utf-8"))
        direct_chunks.append(chunk)
    direct_seconds = db.copy_direct(conn, direct_chunks)
    direct_stored = db.count_events(conn)
    metrics["copy_direct_seconds"] = direct_seconds
    metrics["copy_direct_csv_mb"] = counter["bytes"] / 1048576.0
    metrics["copy_direct_rows_per_s"] = direct_stored / direct_seconds if direct_seconds else 0.0
    metrics["copy_direct_mb_s"] = metrics["copy_direct_csv_mb"] / direct_seconds if direct_seconds else 0.0
    log.metric("copy_direct_seconds", metrics["copy_direct_seconds"], 2)
    log.metric("copy_direct_csv_mb", metrics["copy_direct_csv_mb"], 1)
    log.metric("copy_direct_rows_per_s", metrics["copy_direct_rows_per_s"], 0)
    log.metric("copy_direct_mb_s", metrics["copy_direct_mb_s"], 2)
    log.check("copy_direct_rows_match", direct_stored == size, str(direct_stored) + " stored vs " + str(size))

    db.truncate_events(conn)
    log.log("phase=copy_merge rows=" + str(size) + " shard_rows=" + str(config.COPY_SHARD_ROWS))
    counter = {"bytes": 0}
    merge_chunks = []
    for chunk in generator.csv_chunks(events, rows_per_chunk=config.COPY_SHARD_ROWS):
        counter["bytes"] += len(chunk.encode("utf-8"))
        merge_chunks.append(chunk)
    merge_seconds, merge_inserted, merge_samples = db.copy_merge_sharded(conn, merge_chunks, config.COPY_SHARD_ROWS)
    merge_stored = db.count_events(conn)
    metrics["copy_merge_seconds"] = merge_seconds
    metrics["copy_merge_csv_mb"] = counter["bytes"] / 1048576.0
    metrics["copy_merge_rows_per_s"] = merge_stored / merge_seconds if merge_seconds else 0.0
    metrics["copy_merge_mb_s"] = metrics["copy_merge_csv_mb"] / merge_seconds if merge_seconds else 0.0
    shard_latency = summarize([sample["seconds"] * 1000.0 for sample in merge_samples])
    shard_rps = summarize([
        sample["rows"] / sample["seconds"] for sample in merge_samples if sample["seconds"] > 0
    ])
    metrics["copy_merge_shards"] = len(merge_samples)
    metrics["copy_merge_shard_rows"] = config.COPY_SHARD_ROWS
    metrics["copy_merge_shard_p50_ms"] = shard_latency["p50"]
    metrics["copy_merge_shard_p95_ms"] = shard_latency["p95"]
    metrics["copy_merge_shard_p99_ms"] = shard_latency["p99"]
    metrics["copy_merge_shard_max_ms"] = shard_latency["max"]
    metrics["copy_merge_shard_rps_p50"] = shard_rps["p50"]
    log.metric("copy_merge_seconds", metrics["copy_merge_seconds"], 2)
    log.metric("copy_merge_csv_mb", metrics["copy_merge_csv_mb"], 1)
    log.metric("copy_merge_rows_per_s", metrics["copy_merge_rows_per_s"], 0)
    log.metric("copy_merge_mb_s", metrics["copy_merge_mb_s"], 2)
    log.metric("copy_merge_shards", metrics["copy_merge_shards"], 0)
    log.metric("copy_merge_shard_rows", metrics["copy_merge_shard_rows"], 0)
    log.metric("copy_merge_shard_p50_ms", metrics["copy_merge_shard_p50_ms"], 1)
    log.metric("copy_merge_shard_p95_ms", metrics["copy_merge_shard_p95_ms"], 1)
    log.metric("copy_merge_shard_p99_ms", metrics["copy_merge_shard_p99_ms"], 1)
    log.metric("copy_merge_shard_max_ms", metrics["copy_merge_shard_max_ms"], 1)
    log.metric("copy_merge_shard_rps_p50", metrics["copy_merge_shard_rps_p50"], 0)
    log.metric("copy_merge_inserted", merge_inserted, 0)
    log.check("copy_merge_rows_match", merge_stored == size, str(merge_stored) + " stored vs " + str(size))

    window_start = generator.window_start()
    window_end = generator.window_end()
    log.log("phase=rollup days=7 group_by=day,contact,event_name")
    rollup = db.run_rollup(conn, window_start, window_end)
    metrics["rollup_seconds"] = rollup["seconds"]
    metrics["rollup_rows"] = rollup["rows"]
    metrics["rollup_expected_rows"] = rollup["expected_rows"]
    metrics["rollup_consistent"] = rollup["consistent"]
    metrics["rollup_event_count"] = rollup["stored_event_count"]
    log.metric("rollup_seconds", metrics["rollup_seconds"], 2)
    log.metric("rollup_rows", metrics["rollup_rows"], 0)
    log.metric("rollup_expected_rows", metrics["rollup_expected_rows"], 0)
    log.check(
        "rollup_consistent",
        bool(rollup["consistent"]),
        str(rollup["rows"]) + " rows stored, " + str(rollup["expected_rows"]) + " expected",
    )
    log.check(
        "rollup_event_total",
        rollup["stored_event_count"] == size,
        str(rollup["stored_event_count"]) + " events summed vs " + str(size),
    )

    log.log("phase=query_p95 iterations=100 warmup=10")
    query_result = queries.bench(conn, iterations=100, warmup=10)
    metrics["query_contact_p50_ms"] = query_result["contact"]["p50"]
    metrics["query_contact_p95_ms"] = query_result["contact"]["p95"]
    metrics["query_contact_p99_ms"] = query_result["contact"]["p99"]
    metrics["query_event_p50_ms"] = query_result["event"]["p50"]
    metrics["query_event_p95_ms"] = query_result["event"]["p95"]
    metrics["query_event_p99_ms"] = query_result["event"]["p99"]
    log.metric("query_contact_p50_ms", metrics["query_contact_p50_ms"], 1)
    log.metric("query_contact_p95_ms", metrics["query_contact_p95_ms"], 1)
    log.metric("query_contact_p99_ms", metrics["query_contact_p99_ms"], 1)
    log.metric("query_event_p50_ms", metrics["query_event_p50_ms"], 1)
    log.metric("query_event_p95_ms", metrics["query_event_p95_ms"], 1)
    log.metric("query_event_p99_ms", metrics["query_event_p99_ms"], 1)

    sizes_info = db.table_sizes(conn)
    metrics["events_total_mb"] = sizes_info["events_total_mb"]
    metrics["rollup_total_mb"] = sizes_info["rollup_total_mb"]
    metrics["partitions"] = sizes_info["partitions"]
    log.metric("events_total_mb", metrics["events_total_mb"], 1)
    log.metric("rollup_total_mb", metrics["rollup_total_mb"], 1)
    log.metric("partitions", metrics["partitions"], 0)

    contacts = queries.sample_contacts(conn)
    names = queries.sample_event_names(conn)
    plans = queries.explain_queries(conn, contacts, names)
    day0 = generator.day_bounds(0)
    rollup_plan = db.explain_one_day(conn, day0[0], day0[1])
    for line in rollup_plan:
        log.log("plan_rollup " + line)
    for line in plans["contact"]:
        log.log("plan_contact " + line)
    for line in plans["event"]:
        log.log("plan_event " + line)

    log.check("copy_merge_target", metrics["copy_merge_rows_per_s"] >= config.TARGET_INGEST_ROWS_PER_S,
              report.fmt(metrics["copy_merge_rows_per_s"], 0) + " rows/s vs " + report.fmt(config.TARGET_INGEST_ROWS_PER_S, 0))
    if size == 100000:
        log.check("rollup_target", metrics["rollup_seconds"] < config.TARGET_ROLLUP_100K_S,
                  report.fmt(metrics["rollup_seconds"], 2) + " s vs " + report.fmt(config.TARGET_ROLLUP_100K_S, 0) + " s")
    log.log("===== size=" + str(size) + " done in " + report.fmt(time.perf_counter() - started, 2) + " s =====")

    conn.close()
    log.close()

    return {
        "size": size,
        "metrics": metrics,
        "pruning": {"rollup": rollup_plan, "contact": plans["contact"], "event": plans["event"]},
        "log_lines": len(log.lines),
    }


async def run_negative_cases(dsn: str) -> list[dict]:
    log = Logger(config.CHECKS_DIR / "bench-negative.log")
    log.log("===== negative and boundary cases =====")
    server = BenchServer()
    server.start()
    log.log("phase=negative service=child_process endpoint=/v1/events/batch")
    cases = await negative.run_negative(server, dsn)
    server.stop()
    for case in cases:
        log.log(
            "case " + case["id"] + " expected=" + case["expected"] + " actual=" + case["actual"]
            + " result=" + ("pass" if case["pass"] else "fail")
        )
    passed = sum(1 for case in cases if case["pass"])
    log.log("negative_total=" + str(len(cases)) + " passed=" + str(passed))
    log.close()
    return cases


async def run_negative_only() -> int:
    """Run only the six negative/boundary cases, for the bench.all pipeline."""
    dsn = config.database_url()
    config.CHECKS_DIR.mkdir(parents=True, exist_ok=True)
    cases = await run_negative_cases(dsn)
    passed = sum(1 for case in cases if case["pass"])
    print("negative_total=" + str(len(cases)) + " passed=" + str(passed))
    return 0 if passed == len(cases) else 1


async def main_async(sizes: list[int], api_batch: int | None = None, label: str = "",
                     api_only: bool = False) -> int:
    dsn = config.database_url()
    config.CHECKS_DIR.mkdir(parents=True, exist_ok=True)
    admin = config.admin_url(dsn)
    dbname = config.database_name(dsn)
    created = db.ensure_database(admin, dbname)

    if api_only:
        tag = label or "api"
        for size in sizes:
            await run_size(size, dsn, api_batch=api_batch, log_tag=tag, api_only=True)
        print("")
        print("api-only run written: docs/checks/tune-" + tag + "-*.log")
        return 0

    conn = db.connect(dsn)
    env = collect_env(dsn, conn)
    env_log = Logger(config.CHECKS_DIR / "env.log")
    env_log.log("database_name=" + config.describe(dsn) + " created_now=" + ("yes" if created else "no"))
    for key in (
        "cpu_label", "physical_cores", "logical_cores", "ram_gb", "os", "python",
        "pg_version", "shared_buffers", "max_connections", "db_location", "db_name",
        "db_cpu_cores", "db_mem_mb", "db_cpu_label", "db_os", "db_scope", "network_path",
    ):
        env_log.log("env " + key + "=" + str(env[key]))
    env_log.metric("db_rtt_p50_ms", env["db_rtt_p50_ms"], 1)
    env_log.metric("db_rtt_p95_ms", env["db_rtt_p95_ms"], 1)
    env_log.metric("db_rtt_samples", env["db_rtt_samples"], 0)
    env_log.close()

    results = {
        "generated_at": utc_stamp(),
        "env": env,
        "targets": {
            "api_p95_ms": config.TARGET_API_P95_MS,
            "ingest_rows_per_s": config.TARGET_INGEST_ROWS_PER_S,
            "rollup_100k_s": config.TARGET_ROLLUP_100K_S,
            "ref_cores": config.TARGET_REF_CORES,
            "ingest_rows_per_s_per_core": config.TARGET_INGEST_ROWS_PER_S_PER_CORE,
        },
        "sizes": [],
        "negative": [],
        "pruning": {"rollup": [], "contact": [], "event": []},
    }

    for size in sizes:
        item = await run_size(size, dsn)
        results["sizes"].append({"size": size, "metrics": item["metrics"]})
        if not results["pruning"]["rollup"]:
            results["pruning"] = item["pruning"]

    results["negative"] = await run_negative_cases(dsn)
    conn.close()

    metrics_path = config.CHECKS_DIR / "metrics.json"
    metrics_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    markdown = report.build_markdown(results)
    config.DOCS_DIR.mkdir(parents=True, exist_ok=True)
    (config.DOCS_DIR / "bench-report.md").write_text(markdown, encoding="utf-8")
    (config.DOCS_DIR / "bench-report.html").write_text(report.build_html(results, markdown), encoding="utf-8")

    print("")
    print("report written: docs/bench-report.md, docs/bench-report.html")
    print("logs written: docs/checks/bench-*.log, docs/checks/env.log, docs/checks/metrics.json")
    print("next: python -m bench.verify")
    return 0


def parse_sizes(value: str) -> list[int]:
    sizes = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            size = int(part)
        except ValueError:
            raise SystemExit("sizes must be positive integers, got: " + part)
        if size <= 0:
            raise SystemExit("sizes must be positive integers")
        sizes.append(size)
    if not sizes:
        raise SystemExit("at least one size is required")
    return sizes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bench.run", description="Tracking ingest and rollup benchmark")
    parser.add_argument(
        "--sizes",
        default=",".join(str(size) for size in config.DEFAULT_SIZES),
        help="comma separated event counts, default 10000,100000,500000",
    )
    parser.add_argument(
        "--api-batch",
        type=int,
        default=None,
        help="override events per request for the ingest API; default scales with the data size",
    )
    parser.add_argument(
        "--api-only",
        action="store_true",
        help="only measure the ingest API (no COPY/rollup/query phase) and write docs/checks/tune-*.log",
    )
    parser.add_argument(
        "--label",
        default="",
        help="tag used in the tune log file name, e.g. --label batch25",
    )
    parser.add_argument(
        "--negative-only",
        action="store_true",
        help="run only the six negative/boundary cases against the existing schema",
    )
    args = parser.parse_args(argv)
    if args.negative_only:
        return asyncio.run(run_negative_only())
    sizes = parse_sizes(args.sizes)
    api_batch = args.api_batch
    if api_batch is None:
        env_value = os.environ.get("BENCH_API_BATCH", "").strip()
        if env_value.isdigit() and int(env_value) > 0:
            api_batch = int(env_value)
    return asyncio.run(main_async(sizes, api_batch=api_batch, label=args.label, api_only=args.api_only))


if __name__ == "__main__":
    sys.exit(main())
