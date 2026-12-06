# 埋点写入与汇总基准测试（工单 2638 · 埋点与采集）

可一键复跑的基准套件：生成虚构埋点事件，测量采集接口吞吐与 P95、COPY 入库速率、
日汇总耗时、按联系人与事件名查询的 P95，并自动生成报告与逐项达标判定。

全部数据为虚构事件：3 个组织、6 个站点、500 位联系人、12 个事件名、7 天时间窗，
不含任何真实个人信息或企业信息。

## 目录

| 路径 | 内容 |
| --- | --- |
| `bench/generator.py` | 确定性虚构事件生成器（CSV 与 JSON 两种输出） |
| `bench/api.py` | FastAPI 采集服务：批量校验、异步接收、后台 COPY 写入 |
| `bench/serve.py` | 采集服务的子进程入口（打印实际监听端口） |
| `bench/server.py` | 启动/排空/关闭采集服务子进程的控制器 |
| `bench/loader.py` | 并发压测客户端（默认并发 50，逐请求记录延迟） |
| `bench/db.py` | 建表、分区、COPY、合并去重、日汇总、执行计划 |
| `bench/queries.py` | 两类查询的 P95 基准与执行计划 |
| `bench/negative.py` | 负向与边界用例（批量大小、幂等、软删除） |
| `bench/report.py` | 报告渲染（Markdown + HTML，数字与日志同源） |
| `bench/render.py` | 从 `metrics.json` 重新渲染报告，不重跑测量 |
| `bench/verify.py` | 把报告里的每个数字与归档日志逐项比对 |
| `bench/run.py` | 一键复跑入口 |
| `docs/bench-report.md` | 基准报告（脚本生成，请勿手改） |
| `docs/checks/` | 真实运行日志、指标 JSON、截图与比对结果 |
| `tests/test_units.py` | 生成器、统计、CSV 编码与批量校验的单元测试 |

## 环境要求

- Python 3.11 及以上（实测 3.11.9），依赖见 `requirements.txt`。
- PostgreSQL 16（实测 16.16）。连接串只从环境变量 `DATABASE_URL` 读取，
  仓库、日志、报告里都不保存主机、端口、账号或口令。
- 采集服务以独立子进程启动（uvicorn 监听临时端口，端口号由子进程打印给压测进程），
  压测客户端与采集服务不共享解释器，避免 GIL 把两侧的 CPU 抢占混进延迟数据。

安装：

```bash
python -m pip install -r requirements.txt
```

## 配置

只设置一个必需变量：

```text
DATABASE_URL=<PostgreSQL 16 连接串>
```

`DATABASE_URL` 指向的库名就是基准库：脚本会在库里创建 `events`、`daily_rollup` 两张表，
每个数据量开始前 DROP 并重建，不读写库里其他对象。若库不存在，脚本会用同一台服务器的
管理库（默认 `postgres`，可用 `BENCH_ADMIN_DB` 覆盖）执行一次 CREATE DATABASE，
不会 DROP 任何数据库。

可选变量：

| 变量 | 用途 |
| --- | --- |
| `BENCH_ADMIN_DB` | 创建基准库时连接的管理库名，默认 `postgres` |
| `BENCH_DB_LOCATION` | 报告里「数据库位置」一栏的说明文字，用于如实标注是否同机部署 |
| `BENCH_API_BATCH` | 采集接口单批条数覆盖值，默认按数据量自适应 |

## 一键复跑

```bash
python -m bench.run --sizes 10000,100000,500000
```

这条命令依次完成：生成 1 万 / 10 万 / 50 万条虚构事件 → 异步采集接口压测（并发 50）→
同步写入路径压测（每个数据量固定 2.5 万条样本）→ COPY 纯写入 → COPY + 去重入库 →
日汇总 → 两类查询 P95 → 负向与边界用例 → 渲染 `docs/bench-report.md` 与
`docs/bench-report.html`。每个数据量的完整日志写入 `docs/checks/bench-<数据量>.log`，
指标汇总写入 `docs/checks/metrics.json`。

跑完再执行一致性比对（报告数字与归档日志逐项字符级相等）：

```bash
python -m bench.verify
```

只压采集接口、单独验证单批条数的影响（报告「调优 A/B 实测」一节的数据来源）：

```bash
python -m bench.run --sizes 100000,500000 --api-batch 25 --api-only --label batch25
```

归档证据增补后重渲染报告（不重跑测量）：

```bash
python -m bench.render
```

单元测试与截图：

```bash
python -m pytest tests -q
python scripts/make_screenshots.py
```

## 测什么、怎么算

| 指标 | 口径 |
| --- | --- |
| 采集接口吞吐与 P95 | `POST /v1/events/batch`，并发 50，异步 202 应答；P95 取最近秩不插值 |
| 端到端 events/s | 该数据量的事件数除以（接收耗时 + 后台排空耗时） |
| COPY 纯写入 | 直接把 CSV `COPY` 进 `events`，无冲突处理，代表写入上限 |
| COPY + 去重入库 | `COPY` 进临时表后 `INSERT ... SELECT ... ON CONFLICT DO NOTHING`，代表真实链路 |
| 日汇总 | 按日 / 组织 / 联系人 / 事件名聚合 upsert 进 `daily_rollup`，并校验行数与事件总数 |
| 查询 A | 按组织与联系人取最近 50 条（命中 `deleted_at IS NULL` 部分索引） |
| 查询 B | 按事件名 + 单日范围做计数与首页 50 条 |

目标值：采集接口 P95 < 200 ms、COPY 入库 ≥ 5000 行/s、10 万条日汇总 < 60 s。
报告对每个数据量逐项标「达成 / 未达成」，未达成项给出原因分析与调优建议。

## 压测客户端为什么自己写

通用异步 HTTP 客户端在 Windows 上做高并发短请求压测时，客户端自身的调度会成为瓶颈：
同一采集服务、同一并发 50，用它打 `healthz` 只有 84 请求/s（P50 350 ms），换成极简的
HTTP/1.1 长连接客户端打批量写入接口是 461 请求/s（P50 84 ms）。因此 `bench/loader.py`
自带一个只用 `asyncio` 标准库的连接池，逐请求记录延迟；采集服务同时改为独立子进程。
这两处都是测量工具的问题，不是被测系统的性能。

## 表结构与索引

- `events` 按 `occurred_at` 做 RANGE 分区（7 个日分区 + 1 个 default 分区），
  主键 `(id, occurred_at)`，唯一键 `(org_id, event_id, occurred_at)` 用于幂等。
- 两个部分索引：`(org_id, contact_id, occurred_at DESC)` 与
  `(org_id, event_name, occurred_at DESC)`，均带 `deleted_at IS NULL` 谓词。
- `daily_rollup` 主键 `(day, org_id, contact_id, event_name)`，汇总幂等 upsert。
- 业务列遵循项目约定：`id`、`org_id`、`site_id`、`created_at`、`created_by`、
  `updated_at`、`deleted_at`（软删除）。本单不涉及金额字段。

## 负向与边界用例

`python -m bench.run` 结束前自动跑六个用例，结果写入 `docs/checks/bench-negative.log`：

1. 批量大小为 0 → 422，错误码 `batch_empty`。
2. 批量 1001 条（超过上限 1000）→ 422，错误码 `batch_too_large`。
3. 同一批内重复 `event_id` 只落一条（`accepted=2`、`duplicates_in_batch=1`）。
4. 同一批重放两次：第一次 `accepted=5`，第二次 `accepted=0`，库内仍是 5 行。
5. 软删除两行后，联系人查询可见行数从 6 减到 4。
6. 同一批软删除行的日汇总 `event_count` 从 6 减到 4。

## 证据

- `docs/checks/bench-10000.log`、`bench-100000.log`、`bench-500000.log`：真实运行日志，
  每条指标一行 `metric 名称=值`。
- `docs/checks/tune-batch25-100000.log`、`tune-batch25-500000.log`：调优 A/B 日志。
- `docs/checks/bench-negative.log`：负向用例的期望值与实测值。
- `docs/checks/env.log`：机器与数据库信息。
- `docs/checks/metrics.json`：报告与日志共用的指标源。
- `docs/checks/verify-report.log`：`python -m bench.verify` 的比对结论。
- `docs/checks/bench-report.png`、`docs/checks/bench-run-terminal.png`：报告与复跑输出的截图，
  内容与同名日志逐字一致。

## 对接点

本单不依赖其他工单，采集接口自带校验与写入。真实系统里有两处需要替换：

- `org_id`、`site_id`、`contact_id` 目前是基准内部的固定 UUID，生产环境由会员数据中台与
  CRM 提供，写入前应校验归属关系（本基准不依赖这两张表，也不需要它们的接口）。
- 鉴权与限流：采集接口在本基准里没有鉴权，生产环境需按会员端与小程序端的令牌方案接入，
  并在网关层做单组织速率限制。

## 已知缺口

- 数据库不在压测机上（经隧道接入，单次往返约 34 ms），链路往返被放大；绝对数字不代表
  4 核 8 GB 同机部署的表现，判定逻辑与脚本可以复用，验收时需要在目标机复跑同一条命令。
- 采集接口 P95 在 10 万与 50 万条上未达成：单批 250 条时每个请求要在事件循环里校验 250 个
  对象，50 并发下排队明显。把单批降到 25 条可回到 200 ms 以内（见报告「调优 A/B 实测」），
  生产环境应把校验移出事件循环或改用更快的 JSON 解析。
- 分区表无法建立跨分区的全局唯一约束，幂等键实际是 `(org_id, event_id, occurred_at)`；
  客户端重试若改写 `occurred_at` 会重复入库，生产环境应补一张全局去重表。
- 后台写入只有一个 worker，除积压上限外没有额外流控；接收远快于写入时积压体现为
  内存增长与排空时间。
- 未覆盖崩溃恢复、主备切换、长事务等运维场景。
