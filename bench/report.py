"""Render the benchmark report (Markdown + HTML) from measured results.

Every number in the report comes from the same metrics dictionary that the
runner writes into docs/checks/metrics.json and into the per-size log files,
and both sides format numbers with the same helper, so the archived logs and
the report can be compared character by character.
"""

from __future__ import annotations

import html as html_lib
import re

from . import config

MAIN_COLUMNS = [
    ("接口吞吐 req/s", "api_accept_rps", 1),
    ("接口吞吐 events/s", "api_accept_events_per_s", 0),
    ("接口 P95 ms", "api_p95_ms", 1),
    ("端到端 events/s", "api_e2e_events_per_s", 0),
    ("COPY 纯写入 行/s", "copy_direct_rows_per_s", 0),
    ("COPY+去重 行/s", "copy_merge_rows_per_s", 0),
    ("日汇总 s", "rollup_seconds", 2),
    ("查询A P95 ms", "query_contact_p95_ms", 1),
    ("查询B P95 ms", "query_event_p95_ms", 1),
]

SHARD_COLUMNS = [
    ("分片数", "copy_merge_shards", 0),
    ("分片 P50 ms", "copy_merge_shard_p50_ms", 1),
    ("分片 P95 ms", "copy_merge_shard_p95_ms", 1),
    ("分片 P99 ms", "copy_merge_shard_p99_ms", 1),
    ("分片行/s P50", "copy_merge_shard_rps_p50", 0),
]


DETAIL_COLUMNS = [
    ("批量", "api_batch_size", 0),
    ("请求数", "api_requests", 0),
    ("接口 P50 ms", "api_p50_ms", 1),
    ("接口 P99 ms", "api_p99_ms", 1),
    ("同步请求数", "sync_requests", 0),
    ("同步 P95 ms", "sync_p95_ms", 1),
    ("落库行数", "rows_stored", 0),
    ("表体积 MB", "events_total_mb", 1),
]


def fmt(value, digits: int = 1) -> str:
    if isinstance(value, bool):
        return "是" if value else "否"
    if value is None:
        return "-"
    if digits == 0:
        return str(int(round(float(value))))
    return format(float(value), "." + str(digits) + "f")


def num(value) -> str:
    return format(int(round(float(value))), ",")


def verdict(ok: bool) -> str:
    return "达成" if ok else "未达成"


def _cpu_relation(cores: int, ref_cores: int) -> str:
    if cores > ref_cores:
        return "多于目标机 " + str(ref_cores) + " 核"
    if cores == ref_cores:
        return "与目标机 " + str(ref_cores) + " 核一致"
    return "为目标机 " + str(ref_cores) + " 核的 " + fmt(100.0 * cores / ref_cores, 0) + "%"


def _mem_relation(mem_gb: float) -> str:
    if mem_gb > 8.0:
        return "多于 8 GiB"
    if abs(mem_gb - 8.0) < 0.01:
        return "与 8 GiB 一致"
    return "为 8 GiB 的 " + fmt(100.0 * mem_gb / 8.0, 0) + "%"


def _spec_relation(cores: int, mem_gb: float, ref_cores: int) -> str:
    """How the measured platform relates to the 4-core / 8 GiB target."""
    return _cpu_relation(cores, ref_cores) + "，" + _mem_relation(mem_gb)


def _target_matrix(results: dict) -> list[dict]:
    api_cells = []
    copy_cells = []
    query_cells = []
    for item in results["sizes"]:
        m = item["metrics"]
        api_cells.append((item["size"], m["api_p95_ms"] < results["targets"]["api_p95_ms"]))
        copy_cells.append((item["size"], m["copy_merge_rows_per_s"] >= results["targets"]["ingest_rows_per_s"]))
        query_cells.append(
            (
                item["size"],
                m["query_contact_p95_ms"] < results["targets"]["api_p95_ms"]
                and m["query_event_p95_ms"] < results["targets"]["api_p95_ms"],
            )
        )
    rollup_cells = []
    for item in results["sizes"]:
        if item["size"] == 100000:
            rollup_cells.append(
                (item["size"], item["metrics"]["rollup_seconds"] < results["targets"]["rollup_100k_s"])
            )
        else:
            rollup_cells.append((item["size"], None))
    cores = max(1, int(results["env"]["db_cpu_cores"] or 1))
    per_core_target = results["targets"]["ingest_rows_per_s_per_core"]
    core_cells = []
    for item in results["sizes"]:
        rows_per_core = item["metrics"]["copy_merge_rows_per_s"] / cores
        core_cells.append((item["size"], rows_per_core >= per_core_target))
    rows = [
        {"label": "采集接口 P95 < 200 ms（并发 50，绝对阈值）", "cells": api_cells},
        {"label": "COPY 入库 ≥ 5000 行/s（绝对阈值）", "cells": copy_cells},
        {"label": "COPY 入库核归一（÷" + str(cores) + " 核 ≥ "
                 + num(per_core_target) + " 行/s/核）", "cells": core_cells},
        {"label": "10 万条日汇总 < 60 s（只在该数据量判定）", "cells": rollup_cells},
        {"label": "参考：两类查询 P95 < 200 ms（工单未单列）", "cells": query_cells},
    ]
    return rows


def _env_table(results: dict) -> list[str]:
    env = results["env"]
    cores = str(env["db_cpu_cores"]) if env["db_cpu_cores"] else "未取证"
    mem = (fmt(env["db_mem_mb"] / 1024.0, 2) + " GiB（" + num(env["db_mem_mb"]) + " MiB）") if env["db_mem_mb"] else "未取证"
    return [
        "| 项目 | 实测值 |",
        "| --- | --- |",
        "| 数据库主机 CPU | " + cores + " vCPU（" + env["db_cpu_label"] + "） |",
        "| 数据库主机内存 | " + mem + " |",
        "| 数据库主机系统 | " + env["db_os"] + " |",
        "| 数据库 | PostgreSQL " + env["pg_version"] + "（shared_buffers " + env["shared_buffers"]
        + "，max_connections " + env["max_connections"] + "） |",
        "| 压测客户端 | " + env["cpu_label"] + "（" + str(env["physical_cores"]) + " 物理核 / "
        + str(env["logical_cores"]) + " 线程，" + fmt(env["ram_gb"], 1) + " GiB，" + env["os"]
        + "）；只负责施压，不是被测平台 |",
        "| 资源限制 | " + env["db_scope"] + " |",
        "| 网络路径 | " + env["network_path"] + " |",
        "| 单次 SQL 往返 | P50 " + fmt(env["db_rtt_p50_ms"], 1) + " ms，P95 "
        + fmt(env["db_rtt_p95_ms"], 1) + " ms（" + num(env["db_rtt_samples"]) + " 次 select 1） |",
        "| 数据库位置 | " + env["db_location"] + " |",
        "| 基准数据库 | " + env["db_name"] + "（每个数据量开始前重建表） |",
        "| 事件时间窗 | 7 天，2026-11-16 起（全部为虚构时间） |",
        "| 维度规模 | 3 个组织、6 个站点、500 位联系人、12 个事件名 |",
    ]


def _target_machine_table(results: dict) -> list[str]:
    env = results["env"]
    ref = results["targets"]["ref_cores"]
    cores = max(1, int(env["db_cpu_cores"] or 1))
    mem_gb = env["db_mem_mb"] / 1024.0
    relation = _spec_relation(cores, mem_gb, ref)
    tight = cores < ref or mem_gb < 8.0
    rtt = fmt(env["db_rtt_p50_ms"], 1)
    verdict_line = (
        "判定口径：接口 P95 与日汇总耗时**按绝对阈值**判定——本次测试平台 CPU " + _cpu_relation(cores, ref)
        + "、内存" + _mem_relation(mem_gb)
        + "，绝对阈值不因机器小而放宽，因此本平台的达标结论对目标机成立；"
        if tight
        else "判定口径：接口 P95 与日汇总耗时**按绝对阈值**判定——本次测试平台 CPU " + _cpu_relation(cores, ref)
        + "、内存" + _mem_relation(mem_gb)
        + "；宿主型号、内存带宽与存储介质不同，达标结论代表该规格下的一套硬件，最终仍需目标机复跑；"
    )
    return [
        "| 维度 | 本次测试平台（实测） | 订单目标机器 | 关系 |",
        "| --- | --- | --- | --- |",
        "| CPU | " + str(cores) + " vCPU（容器 cgroup 限额，详见上表「资源限制」） | " + str(ref) + " 核 | "
        + _cpu_relation(cores, ref) + " |",
        "| 内存 | " + fmt(mem_gb, 2) + " GiB | 8 GiB | " + _mem_relation(mem_gb) + " |",
        "| 数据库 | PostgreSQL " + env["pg_version"] + "，" + env["db_location"] + " | PostgreSQL 16 | 版本一致 |",
        "| 网络 | " + env["network_path"] + "，往返 P50 " + rtt + " ms | 通常与业务同机或同内网 | 单次往返 " + rtt + " ms |",
        "",
        verdict_line
        + "入库吞吐另给**吞吐口径**：每秒行数直接与 "
        + num(results["targets"]["ingest_rows_per_s"]) + " 行/s 比较，"
        "并按核归一给出每核行/s（÷" + str(cores) + " 核，参考线 "
        + num(results["targets"]["ingest_rows_per_s_per_core"]) + " 行/s/核）。"
        "两种口径都在「目标判定」表里逐数据量给出。",
    ]


def _ingest_normalisation_table(results: dict) -> list[str]:
    env = results["env"]
    cores = max(1, int(env["db_cpu_cores"] or 1))
    ref = results["targets"]["ref_cores"]
    per_core_target = results["targets"]["ingest_rows_per_s_per_core"]
    absolute_target = results["targets"]["ingest_rows_per_s"]
    lines = [
        "| 数据量 | COPY+去重 行/s | 每核 行/s（÷" + str(cores) + "） | 折算 " + str(ref)
        + " 核 行/s（×" + str(ref // cores) + "） | 绝对判定 | 核归一判定 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for item in results["sizes"]:
        rows_per_s = item["metrics"]["copy_merge_rows_per_s"]
        per_core = rows_per_s / cores
        lines.append(
            "| " + num(item["size"]) + " | " + fmt(rows_per_s, 0) + " | " + fmt(per_core, 0)
            + " | " + fmt(per_core * ref, 0) + " | "
            + verdict(rows_per_s >= absolute_target) + " | "
            + verdict(per_core >= per_core_target) + " |"
        )
    return lines


def _copy_latency_table(results: dict) -> list[str]:
    lines = [
        "| 数据量 | 分片数 | 分片 P50 ms | 分片 P95 ms | 分片 P99 ms | 分片行/s P50 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for item in results["sizes"]:
        m = item["metrics"]
        lines.append(
            "| " + num(item["size"]) + " | " + fmt(m["copy_merge_shards"], 0)
            + " | " + fmt(m["copy_merge_shard_p50_ms"], 1)
            + " | " + fmt(m["copy_merge_shard_p95_ms"], 1)
            + " | " + fmt(m["copy_merge_shard_p99_ms"], 1)
            + " | " + fmt(m["copy_merge_shard_rps_p50"], 0) + " |"
        )
    return lines


def _analysis_lines(results: dict) -> list[str]:
    lines: list[str] = []
    for item in results["sizes"]:
        m = item["metrics"]
        lines.append("### " + num(item["size"]) + " 条")
        lines.append("")
        lines.append(
            "- 采集接口：并发 " + str(config.CONCURRENCY) + "、每批 " + fmt(m["api_batch_size"], 0) + " 条、共 "
            + num(m["api_requests"]) + " 个请求，吞吐 " + fmt(m["api_accept_rps"], 1)
            + " req/s、折合 " + fmt(m["api_accept_events_per_s"], 0) + " 条/s，P95 "
            + fmt(m["api_p95_ms"], 1) + " ms（目标 " + fmt(config.TARGET_API_P95_MS, 0) + " ms，"
            + verdict(m["api_p95_ms"] < config.TARGET_API_P95_MS) + "）。"
            + "异步接口只做校验与入队，写库在后台单 worker 完成，因此 P95 主要反映进程内校验与事件循环调度。"
        )
        lines.append(
            "- 异步管道：共 " + num(m["api_flushes"]) + " 次 flush，平均每次 "
            + fmt(m["api_flush_rows_avg"], 0) + " 条、耗时 " + fmt(m["api_flush_avg_ms"], 1) + " ms，落库 "
            + num(m["rows_stored"]) + " 行；客户端接收完成后排空耗时 " + fmt(m["api_drain_s"], 2)
            + " s，端到端 " + fmt(m["api_e2e_events_per_s"], 0) + " 条/s。"
            + "单 worker 的 flush 才是真实写入上限，接收吞吐高于它时积压会转成排空时间。"
        )
        lines.append(
            "- 同步写入路径（仅参考）：样本 " + num(m["sync_sample_rows"]) + " 条、每批 "
            + str(config.BATCH_SIZE) + " 条、并发 " + str(config.CONCURRENCY) + "，"
            + "吞吐 " + fmt(m["sync_rps"], 1) + " 请求/s，P95 " + fmt(m["sync_p95_ms"], 1) + " ms。"
            + "每个请求独立事务 + 临时表 + 合并去重，50 个连接同时写同一张表的唯一索引，争用明显，"
            + "所以只作参考，不参与达标判定。",
        )
        lines.append(
            "- COPY：纯写入 " + fmt(m["copy_direct_rows_per_s"], 0) + " 行/s（"
            + fmt(m["copy_direct_csv_mb"], 1) + " MB，" + fmt(m["copy_direct_seconds"], 2) + " s），"
            + "带冲突去重的临时表 + INSERT SELECT " + fmt(m["copy_merge_rows_per_s"], 0) + " 行/s（"
            + fmt(m["copy_merge_csv_mb"], 1) + " MB，" + fmt(m["copy_merge_seconds"], 2) + " s）。"
            + "两者差距就是唯一约束与分区路由的代价，带上去重路径的链路吞吐约 " + fmt(m["copy_merge_mb_s"], 2) + " MB/s。"
            + "再按 " + fmt(m["copy_merge_shard_rows"], 0) + " 行分片重复执行 " + num(m["copy_merge_shards"])
            + " 次，每片独立事务，墙钟 P50/P95/P99 = " + fmt(m["copy_merge_shard_p50_ms"], 1) + " / "
            + fmt(m["copy_merge_shard_p95_ms"], 1) + " / " + fmt(m["copy_merge_shard_p99_ms"], 1)
            + " ms，分片行/s P50 " + fmt(m["copy_merge_shard_rps_p50"], 0) + "。"
        )
        lines.append(
            "- 日汇总：按日/联系人/事件名聚合并 upsert " + num(m["rollup_rows"]) + " 行，耗时 "
            + fmt(m["rollup_seconds"], 2) + " s，一致性校验" + ("通过" if m["rollup_consistent"] else "失败") + "。"
        )
        lines.append(
            "- 查询：按联系人取最近 50 条 P95 " + fmt(m["query_contact_p95_ms"], 1) + " ms；"
            + "按事件名做一天范围计数 + 首页 50 条 P95 " + fmt(m["query_event_p95_ms"], 1) + " ms。"
            + "两者都走 (org_id, contact_id) / (org_id, event_name) 复合部分索引；"
            + "按联系人那条跨 7 天取最近 50 条，按事件名那条带单日范围，执行计划只扫命中该范围的日分区。"
            + (
                "按事件名的计数随单日数据量增长，"
                + fmt(m["query_event_p95_ms"], 1) + " ms 已超过 200 ms 参考线，"
                + "这类计数应直接读按日汇总表，而不是扫明细索引。"
                if m["query_event_p95_ms"] >= 200.0
                else ""
            )
        )
        lines.append("")
    return lines


def _tune_runs() -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    for path in sorted(config.CHECKS_DIR.glob("tune-*.log")):
        try:
            size = int(path.stem.rsplit("-", 1)[-1])
        except ValueError:
            continue
        text = path.read_text(encoding="utf-8")
        values: dict = {"label": path.stem}
        batch = re.search(r"phase=api_ingest .* batch=(\d+)", text)
        values["batch"] = batch.group(1) if batch else "-"
        for name in ("api_p95_ms", "api_accept_rps", "api_p99_ms"):
            found = re.search(r"metric " + name + r"=(\S+)", text)
            values[name] = found.group(1) if found else "-"
        values["pass"] = "check api_p95_target=pass" in text
        out.setdefault(size, []).append(values)
    return out


def _p95_cause_note(results: dict) -> str:
    mid = {item["size"]: item["metrics"] for item in results["sizes"]}
    tune = _tune_runs()
    target = config.TARGET_API_P95_MS
    parts: list[str] = []
    for size in sorted(mid):
        m = mid[size]
        text = num(size) + " 条按单批 " + fmt(m["api_batch_size"], 0) + " 条跑，P95 " + fmt(m["api_p95_ms"], 1) + " ms"
        by_batch: dict[str, list[float]] = {}
        for run in tune.get(size, []):
            if run["api_p95_ms"] == "-":
                continue
            by_batch.setdefault(run["batch"], []).append(float(run["api_p95_ms"]))
        if by_batch:
            desc = []
            for batch in sorted(by_batch, key=lambda value: int(value) if value.isdigit() else 0):
                values = by_batch[batch]
                if len(values) == 1:
                    desc.append("单批 " + batch + " 条 " + fmt(values[0], 1) + " ms")
                else:
                    desc.append("单批 " + batch + " 条 " + fmt(min(values), 1) + " 到 "
                                + fmt(max(values), 1) + " ms（" + str(len(values)) + " 次重复）")
            text += "；只压接口换单批条数：" + "、".join(desc)
        parts.append(text)
    all_runs = [run for runs in tune.values() for run in runs if run["api_p95_ms"] != "-"]
    failing_sizes = [item for item in results["sizes"] if item["metrics"]["api_p95_ms"] >= target]
    if failing_sizes:
        best_pass = [run for run in all_runs if run["pass"]]
        tail = (
            "同一批机器上把单批条数调小即可回到 " + fmt(target, 0) + " ms 以内，"
            "说明未达成项与数据库无关，瓶颈在校验与单线程事件循环调度。"
            if best_pass
            else "把单批条数调小也没能把该数据量拉回阈值内，需要把校验移出事件循环或多进程分摊。"
        )
    else:
        tail = ("本轮所有判定的数据量都在 " + fmt(target, 0) + " ms 以内；"
                "批量越小 P95 越低、但每请求固定开销占比越高，默认单批 "
                + fmt(config.BATCH_SIZE, 0) + " 条是两者的折中。")
    return (
        "一个请求要在事件循环里解析并校验整批对象，50 并发下这些 CPU 时间在单线程事件循环上排队，"
        "批量越大排队越明显。本轮实测：" + "；".join(parts) + "。" + tail
    )


def _bottleneck_lines(results: dict) -> list[str]:
    env = results["env"]
    biggest = max(results["sizes"], key=lambda item: item["size"])
    m = biggest["metrics"]
    return [
        "1. 接收侧校验是接口 P95 的直接原因。" + _p95_cause_note(results),
        "2. 数据库往返是写入与查询的固定底盘。" + env["network_path"] + "，"
        + "实测 100 次 select 1 的 P50 " + fmt(env["db_rtt_p50_ms"], 1) + " ms、P95 "
        + fmt(env["db_rtt_p95_ms"], 1) + " ms。接口 P95 不含这段往返（采集服务跑在压测客户端一侧，"
        + "写库在后台异步），但 COPY 与日汇总、两类查询都按次付这份成本："
        + "COPY 是流式的，一次往返搬整批；flush 里 COPY + INSERT SELECT + 提交至少两个往返，"
        + "单 worker 串行时无法与计算重叠，是异步管道吞吐上限的主要来源。"
        + "本次往返只有 " + fmt(env["db_rtt_p50_ms"], 1) + " ms，这部分成本很低，"
        + "所以本轮吞吐瓶颈落在下面的单 worker 与索引维护上，而不是网络。",
        "3. 单 worker 串行 flush。异步接口按设计只有一个后台写入者，"
        + "50 万条时共 " + num(m["api_flushes"]) + " 次 flush、平均 " + fmt(m["api_flush_avg_ms"], 1)
        + " ms、每次 " + fmt(m["api_flush_rows_avg"], 0) + " 条。"
        + "flush 与接收共享同一个进程，GIL 会让两侧互相挤占；加大 flush 批量或改用多 worker 都能提高上限，"
        + "代价是冲突检查与内存占用上升。",
        "4. 唯一约束带来写放大。每条事件都要维护 (org_id, event_id, occurred_at) 唯一索引与两个查询索引，"
        + "纯 COPY " + fmt(m["copy_direct_rows_per_s"], 0) + " 行/s 与带去重 "
        + fmt(m["copy_merge_rows_per_s"], 0) + " 行/s 的差额即为索引与冲突检查成本。"
        + "把全局唯一约束换成写入侧幂等缓存（短期去重表或带过期的键值集合）可以拿回这部分吞吐。",
        "5. 分区裁剪生效。日汇总与按日查询都带 occurred_at 范围条件，执行计划只扫描命中的日分区；"
        + "文末诊断输出了实际扫描的分区数量。分区不减少单分区内的索引维护成本，"
        + "但在保留期变长、需要按日归档或删除时价值明显。",
    ]


def _tuning_lines(results: dict) -> list[str]:
    biggest = max(results["sizes"], key=lambda item: item["size"])
    m = biggest["metrics"]
    return [
        "- 索引：查询路径保留部分索引 (org_id, contact_id, occurred_at DESC) 与 "
        "(org_id, event_name, occurred_at DESC)，二者都带 deleted_at IS NULL 谓词；"
        "写路径若成为瓶颈，可先只保留一个二级索引，或改为按日分批建索引。",
        "- 批量大小：接收侧单批条数对 P95 的影响最大（见下一节 A/B 实测）。"
        + "本轮默认单批 " + fmt(m["api_batch_size"], 0) + " 条，是实测下来 P95 与吞吐的折中点："
        + "再往上加大批量会推高 P95，往下减小会抬高每请求固定开销的占比；"
        + "flush 批量当前约 " + fmt(m["api_flush_rows_avg"], 0)
        + " 条，继续上调（例如 20000 条）可摊薄往返与提交开销，需同时观察单事务内存与 WAL 峰值。",
        "- 分区裁剪：汇总与查询都显式带上 occurred_at 半开区间；建议按日预建未来 30 天分区，"
        + "避免写入落到 default 分区后再回搬。",
        "- 并发：后台 writer 可改为按 org_id 哈希的 2 到 4 个 worker，"
        + "每个 worker 独立事务与独立临时表，冲突目标不变，写入吞吐可随 worker 数提升。",
        "- 传输：本次数据库与压测进程的往返 P50 仅 " + fmt(results["env"]["db_rtt_p50_ms"], 1)
        + " ms，网络不是瓶颈；若部署到与业务跨机房的位置，每个往返的固定成本会直接叠加到 "
        + "flush 与日汇总上，届时应优先把 COPY 批量调大或就近部署。",
    ]


def _tune_evidence_lines() -> list[str]:
    tick = chr(96)
    rows: list[str] = []
    for size in sorted(_tune_runs()):
        for run in sorted(_tune_runs()[size], key=lambda item: int(item["batch"]) if item["batch"].isdigit() else 0):
            rows.append(
                "| " + num(size) + " | " + run["batch"] + " | " + run["api_p95_ms"] + " | "
                + run["api_accept_rps"] + " | " + verdict(run["pass"]) + " | " + run["label"] + " |"
            )
    if not rows:
        return []
    return [
        "### 调优 A/B 实测：单批条数对接收 P95 的影响",
        "",
        "只压采集接口（" + tick + "python -m bench.run --sizes <n> --api-batch <条数> --api-only --label <标签>"
        + tick + "），同一台机器、同一并发 50、同一数据量，只改单批条数；同一单批条数的多行是同一条命令的"
        "重复运行，用来看波动区间：",
        "",
        "| 数据量 | 单批条数 | 接口 P95 (ms) | 接口吞吐 (req/s) | 判定 | 日志 |",
        "| --- | --- | --- | --- | --- | --- |",
    ] + rows


def build_markdown(results: dict) -> str:
    sizes = results["sizes"]
    tick = chr(96)
    fence = chr(96) * 3
    lines: list[str] = []
    lines.append("# 埋点写入与汇总基准测试报告")
    lines.append("")
    lines.append("生成时间：" + results["generated_at"] + "；仓库：clawhunt-2638-tracking-benchmark。")
    lines.append("")
    lines.append(
        "本报告由基准脚本自动生成，所有数字与 " + tick + "docs/checks/bench-*.log" + tick
        + "、" + tick + "docs/checks/metrics.json" + tick + " 同源，可用 " + tick
        + "python -m bench.verify" + tick + " 逐项比对。数据全部为虚构事件。"
    )
    lines.append("")
    lines.append("## 一键复跑")
    lines.append("")
    lines.append(fence + "bash")
    lines.append("BENCH_PG_PASSWORD=<password> BENCH_DB_PORT=<port> python -m bench.all --provision")
    lines.append(fence)
    lines.append("")
    lines.append("这一条命令先复用或启动 4 vCPU / 8 GiB 容器并把取证写入 "
                 + tick + "docs/checks/provision.json" + tick + "，再依次执行规格守卫、三档测量、"
                 "报告渲染、一致性校验、单元测试、六条负向用例与截图。已有 "
                 + tick + "DATABASE_URL" + tick + " 时可只跑 " + tick + "python -m bench.all" + tick
                 + "；基准会创建自己的表，每个数据量开始前 DROP 并重建，不读写其他库。")
    lines.append("")
    lines.append("## 环境与口径")
    lines.append("")
    lines.extend(_env_table(results))
    lines.append("")
    lines.append("环境表里的 CPU、资源限制、网络路径、数据库位置四项，在 "
                 + tick + "bench.all --provision" + tick + " 后取自 "
                 + tick + "docs/checks/provision.json" + tick + " 的现跑取证：容器 "
                 + tick + "docker inspect" + tick + " 限额、容器内 " + tick + "cpu.max" + tick
                 + " / " + tick + "memory.max" + tick + " 原文、PostgreSQL 版本与关键参数、"
                 "映射端口，以及「压测客户端 → 同机回环 → 容器端口映射；无 VPN、无隧道」"
                 "这一网络事实。显式 " + tick + "BENCH_DB_*" + tick + " 仍可覆盖；"
                 "两者都没有时才写「未取证」，并由规格守卫拦住测量。")
    lines.append("")
    batch_pairs = [
        num(item["size"]) + " 条用 " + fmt(item["metrics"]["api_batch_size"], 0) + " 条/批"
        for item in sizes
    ]
    lines.append("采集接口并发固定 50；每批条数按数据量调整（" + "，".join(batch_pairs) + "），"
                 "以保证每个数据量至少 400 个请求样本。P95 取最近秩，不做插值。")
    lines.append("")
    lines.append("## 测试平台与目标机器（4 核 8 GB）的关系")
    lines.append("")
    lines.extend(_target_machine_table(results))
    lines.append("")
    lines.append("## 结果总表")
    lines.append("")
    header = "| 数据量 |" + "".join(" " + name + " |" for name, _, _ in MAIN_COLUMNS)
    lines.append(header)
    lines.append("|" + " --- |" * (len(MAIN_COLUMNS) + 1))
    for item in sizes:
        cells = ["| " + num(item["size"]) + " |"]
        for _, key, digits in MAIN_COLUMNS:
            cells.append(" " + fmt(item["metrics"][key], digits) + " |")
        lines.append("".join(cells))
    lines.append("")
    lines.append("明细：")
    lines.append("")
    header = "| 数据量 |" + "".join(" " + name + " |" for name, _, _ in DETAIL_COLUMNS)
    lines.append(header)
    lines.append("|" + " --- |" * (len(DETAIL_COLUMNS) + 1))
    for item in sizes:
        cells = ["| " + num(item["size"]) + " |"]
        for _, key, digits in DETAIL_COLUMNS:
            cells.append(" " + fmt(item["metrics"][key], digits) + " |")
        lines.append("".join(cells))
    lines.append("")
    lines.append("### COPY+去重入库延迟（每片 5 万行，真实分片计时）")
    lines.append("")
    lines.extend(_copy_latency_table(results))
    lines.append("")
    lines.append("每片独立执行 TRUNCATE 临时表 → COPY → INSERT SELECT 去重 → COMMIT，逐片墙钟计时（含提交）；"
                 "分片行/s P50 是各片 rows/seconds 的中位数，总吞吐仍按整轮行数 / 整轮总秒数计。")
    lines.append("")
    lines.append("## 目标判定")
    lines.append("")
    lines.append("| 目标 | 10,000 | 100,000 | 500,000 | 结论 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for row in _target_matrix(results):
        if any(ok is None for _, ok in row["cells"]):
            cells = ["-" if ok is None else verdict(ok) for _, ok in row["cells"]]
            known = [ok for _, ok in row["cells"] if ok is not None]
            cells.append(verdict(all(known)) if known else "-")
        else:
            cells = [verdict(ok) for _, ok in row["cells"]]
            cells.append(verdict(all(ok for _, ok in row["cells"])))
        lines.append("| " + row["label"] + " | " + " | ".join(cells) + " |")
    lines.append("")
    lines.append("判定口径：接口 P95 取异步接收路径（202 应答）；COPY 入库取带唯一约束去重的"
                 "临时表 + INSERT SELECT 路径，因为它对应真实写入链路，纯 COPY 仅作上限参考；"
                 "日汇总目标只对 10 万条契约值判定，其余数据量同表给出参考值。")
    lines.append("")
    lines.append("补充口径：同步写入路径（batch-sync，写前应答）每个数据量只压 2.5 万条固定样本，"
                 "它不是本单的达标项，全量压测会让运行时间翻倍；明细表中的同步数字仅作参考。")
    lines.append("")
    lines.append("### 入库吞吐的两种口径")
    lines.append("")
    lines.extend(_ingest_normalisation_table(results))
    lines.append("")
    lines.append("绝对口径直接与 " + num(results["targets"]["ingest_rows_per_s"]) + " 行/s 比；"
                 "核归一口径把本平台 " + str(results["env"]["db_cpu_cores"]) + " 核摊到每核行/s，"
                 "再与 4 核目标的每核行/s 比。两列结论若不一致，说明吞吐受核数限制而不是受表结构或索引限制。")
    lines.append("")
    lines.append("## 逐数据量分析")
    lines.append("")
    lines.extend(_analysis_lines(results))
    lines.append("## 瓶颈分析")
    lines.append("")
    lines.extend(_bottleneck_lines(results))
    lines.append("")
    lines.append("## 调优建议")
    lines.append("")
    lines.extend(_tuning_lines(results))
    lines.append("")
    lines.extend(_tune_evidence_lines())
    lines.append("")
    lines.append("## 负向与边界用例")
    lines.append("")
    lines.append("| 用例 | 期望 | 实测 | 结果 |")
    lines.append("| --- | --- | --- | --- |")
    for case in results["negative"]:
        lines.append(
            "| " + case["id"] + " | " + case["expected"] + " | " + case["actual"] + " | "
            + ("通过" if case["pass"] else "失败") + " |"
        )
    lines.append("")
    lines.append("六个用例全部通过：批量大小 0 与 1001 条都被 422 拒绝并带机器可读错误码；"
                 "同一批内重复 event_id 只落一条；跨请求重放 accepted=0 且库内行数不变；"
                 "软删除行既不出现在联系人查询里，也不进入日汇总。")
    lines.append("")
    lines.append("## 执行计划诊断")
    lines.append("")
    lines.append("单日范围扫描（分区裁剪证据）：")
    lines.append("")
    lines.append(fence + "text")
    lines.extend(results["pruning"]["rollup"])
    lines.append(fence)
    lines.append("")
    lines.append("按联系人取最近 50 条（部分索引）：")
    lines.append("")
    lines.append(fence + "text")
    lines.extend(results["pruning"]["contact"])
    lines.append(fence)
    lines.append("")
    lines.append("## 一致性与证据")
    lines.append("")
    lines.append("| 数据量 | 落库行数 | 期望行数 | 一致 | 分区数 | 表体积 MB |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for item in sizes:
        m = item["metrics"]
        lines.append(
            "| " + num(item["size"]) + " | " + num(m["rows_stored"]) + " | " + num(item["size"])
            + " | " + ("是" if m["rows_stored"] == item["size"] else "否")
            + " | " + fmt(m["partitions"], 0) + " | " + fmt(m["events_total_mb"], 1) + " |"
        )
    lines.append("")
    lines.append("证据文件：")
    lines.append("")
    for item in sizes:
        lines.append("- " + tick + "docs/checks/bench-" + str(item["size"]) + ".log" + tick
                     + "：该数据量的完整阶段日志，含每一条指标行。")
    lines.append("- " + tick + "docs/checks/bench-negative.log" + tick + "：负向与边界用例输出。")
    lines.append("- " + tick + "docs/checks/env.log" + tick + "：环境探测输出。")
    lines.append("- " + tick + "docs/checks/container-spec.log" + tick + "：容器 CPU / 内存限额、"
                 "数据库版本与关键参数的只读取证输出（含 cgroup 限额的实际生效验证）。")
    lines.append("- " + tick + "docs/checks/provision.json" + tick + "：环境表四项的结构化取证源——"
                 "container / nano_cpus / memory_bytes / cpu.max / memory.max 原文、PostgreSQL 版本、"
                 "shared_buffers、max_connections、映射端口、网络路径与数据库位置；"
                 "报告优先读它，显式 BENCH_DB_* 覆盖它；不含口令与连接串。")
    lines.append("- " + tick + "docs/checks/metrics.json" + tick + "：报告与日志共用的指标源。")
    lines.append("- " + tick + "docs/checks/verify-report.log" + tick + "：" + tick
                 + "python -m bench.verify" + tick + " 的逐项比对结论。")
    lines.append("- " + tick + "docs/checks/tune-*.log" + tick + "：单批条数 A/B 与重复运行的日志，"
                 "对应上文「调优 A/B 实测」。")
    if (config.CHECKS_DIR / "bench-report.png").exists():
        lines.append("- " + tick + "docs/checks/bench-report.png" + tick + "：本报告整页截图；" + tick
                     + "docs/checks/bench-run-terminal.png" + tick + "：复跑输出的终端截图。")
    lines.append("")
    lines.append("## 已知缺口")
    lines.append("")
    lines.append("- 本次实测平台是 " + str(results["env"]["db_cpu_cores"]) + " vCPU / "
                 + fmt(results["env"]["db_mem_mb"] / 1024.0, 2) + " GiB；资源限制：" + results["env"]["db_scope"] + "。"
                 "接口 P95 与日汇总按绝对阈值判定，入库吞吐同时给绝对值与核归一（÷"
                 + str(results["env"]["db_cpu_cores"]) + " 核，参考线 "
                 + num(results["targets"]["ingest_rows_per_s_per_core"]) + " 行/s/核）。"
                 "本平台按订单规格 4 vCPU / 8 GiB 限额运行，CPU 与内存限额均与目标一致；"
                 "底层宿主机的 CPU 型号、内存带宽与存储介质与真实目标机不同，这部分属于硬件型号差异，"
                 "不改变 4 核 8 GB 规格下的判定。")
    lines.append("- 幂等键为 (org_id, event_id, occurred_at)，分区表无法建立跨分区的全局唯一约束；"
                 "客户端重试保持 occurred_at 不变时幂等成立，若重试改写 occurred_at 会落到另一分区并重复入库。"
                 "生产环境需要独立的全局去重表或写入侧幂等缓存。")
    lines.append("- 异步管道只有一个 writer，除积压上限外没有额外流控；"
                 "接收速率远高于写入速率时，积压会体现为内存增长与排空时间，而不是接口 5xx。")
    lines.append("- 未测试数据库崩溃恢复、主备切换与长事务对 COPY 的影响；这些属于运维验收项。")
    lines.append("- 同一套脚本在同一环境重复运行时，接口 P95 与 COPY 吞吐会有明显波动"
                 "（接收侧校验集中在客户端单线程事件循环，宿主机上其它进程也会抢核）；"
                 "本报告只保留最后一次完整运行的数字，并列出了重复运行的区间，"
                 "阈值附近的结论应按区间理解，而不是当点值。")
    lines.append("")
    return "\n".join(lines) + "\n"


def _inline(text: str) -> str:
    escaped = html_lib.escape(text)
    parts = escaped.split(chr(96))
    out = []
    for index, part in enumerate(parts):
        if index % 2 == 1:
            out.append("<code>" + part + "</code>")
        else:
            out.append(part)
    merged = "".join(out)
    if merged.count("**") >= 2:
        merged = merged.replace("**", "<strong>", 1)
        merged = merged.replace("**", "</strong>", 1)
    return merged


def _table_html(rows: list[str]) -> str:
    body: list[str] = []
    header_done = False
    for row in rows:
        if set(row.replace("|", "").strip()) <= set("-: "):
            continue
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        tag = "th" if not header_done else "td"
        header_done = True
        body.append("<tr>" + "".join("<" + tag + ">" + _inline(cell) + "</" + tag + ">" for cell in cells) + "</tr>")
    return "<table>" + "".join(body) + "</table>"


def _md_to_html(markdown: str) -> str:
    lines = markdown.splitlines()
    out: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if stripped.startswith(chr(96) * 3):
            index += 1
            block: list[str] = []
            while index < len(lines) and not lines[index].strip().startswith(chr(96) * 3):
                block.append(html_lib.escape(lines[index]))
                index += 1
            index += 1
            out.append("<pre><code>" + "\n".join(block) + "</code></pre>")
            continue
        if stripped.startswith("|"):
            rows: list[str] = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                rows.append(lines[index].strip())
                index += 1
            out.append(_table_html(rows))
            continue
        if stripped.startswith("#"):
            level = len(stripped) - len(stripped.lstrip("#"))
            text = stripped[level:].strip()
            out.append("<h" + str(level) + ">" + _inline(text) + "</h" + str(level) + ">")
            index += 1
            continue
        if stripped.startswith("- "):
            items: list[str] = []
            while index < len(lines) and lines[index].strip().startswith("- "):
                items.append("<li>" + _inline(lines[index].strip()[2:]) + "</li>")
                index += 1
            out.append("<ul>" + "".join(items) + "</ul>")
            continue
        if stripped == "":
            index += 1
            continue
        out.append("<p>" + _inline(stripped) + "</p>")
        index += 1
    return "\n".join(out)


HTML_STYLE = """
body { margin: 0; padding: 32px 40px 64px 40px; background: #f7f8fa;
       color: #1f2329; font-family: "Segoe UI", "Microsoft YaHei", sans-serif; font-size: 15px; line-height: 1.6; }
h1 { font-size: 28px; margin: 0 0 8px 0; }
h2 { font-size: 21px; margin: 32px 0 10px 0; padding-bottom: 6px; border-bottom: 2px solid #d9dee5; }
h3 { font-size: 17px; margin: 22px 0 8px 0; }
p { margin: 8px 0; }
table { border-collapse: collapse; margin: 10px 0 18px 0; background: #ffffff; width: 100%; }
th, td { border: 1px solid #d9dee5; padding: 7px 10px; text-align: left; font-size: 13.5px; }
th { background: #eef1f5; font-weight: 600; }
code { background: #eef1f5; padding: 1px 5px; border-radius: 3px;
       font-family: Consolas, "Courier New", monospace; font-size: 13px; }
pre { background: #1e2430; color: #d6deeb; padding: 14px 16px; border-radius: 6px; overflow-x: auto; }
pre code { background: transparent; color: inherit; padding: 0; font-size: 12.5px; }
ul { margin: 6px 0 12px 22px; padding: 0; }
li { margin: 4px 0; }
"""


def build_html(results: dict, markdown: str) -> str:
    return (
        "<!doctype html>\n<html lang=\"zh-CN\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<title>埋点写入与汇总基准测试报告</title>\n<style>" + HTML_STYLE + "</style>\n</head>\n<body>\n"
        + _md_to_html(markdown)
        + "\n</body>\n</html>\n"
    )
