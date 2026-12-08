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
| `bench/provision.py` | 起库或复用 4 vCPU / 8 GiB 容器，等 `pg_isready`，现跑取证写 `container-spec.log` |
| `bench/spec.py` | 规格守卫：核对容器限额；无容器时只接受显式 4 核 / 8 GiB 声明并给 WARN |
| `bench/all.py` | 单命令入口：规格守卫 → 测量 → 渲染 → 校验 → pytest → 负向复跑 → 截图，汇总到 `run-all.log` |
| `bench/run.py` | 测量主程序（三档 + 负向），也是 `bench.all` 的第一步 |
| `docs/bench-report.md` | 基准报告（脚本生成，请勿手改） |
| `docs/bench-report-2vcpu.md` | 对照报告：2 vCPU 云实例（上一轮原文，只作平台规格对照） |
| `docs/checks/` | 真实运行日志、指标 JSON、截图与比对结果 |
| `tests/test_units.py` | 生成器、统计、CSV 编码与批量校验的单元测试 |

## 环境要求

- Python 3.11 及以上（实测 3.11.9），依赖见 `requirements.txt`。
- PostgreSQL 16（实测 16.16）。连接串只从环境变量 `DATABASE_URL` 读取，
  仓库、日志、报告里都不保存主机、端口、账号或口令。
- 本次验收用的数据库实例：**Docker 容器，限额 4 vCPU / 8 GiB**（与订单目标 4 核 8 GB 一致），
  PostgreSQL 16.16（Debian 构建），库名 `loadbench`，空库起测；压测客户端与数据库在同一台
  宿主机，经回环地址连到容器映射端口。`python -m bench.provision` 会复用或创建该容器、
  轮询 `pg_isready`，并把当轮的限额与 `pg_settings` 取证写到 `docs/checks/container-spec.log`。
  容器限额的取证命令（在宿主机上执行，只读）：

  ```bash
  docker inspect pg16bench --format '{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}'
  docker exec pg16bench sh -c 'cat /sys/fs/cgroup/cpu.max /sys/fs/cgroup/memory.max'
  ```

  第一条应输出 `4000000000 8589934592`（4 核 / 8 GiB），第二条应输出
  `400000 100000` 与 `8589934592`。完整取证输出与数据库版本见
  `docs/checks/container-spec.log`。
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
| `BENCH_CONTAINER` | 容器名，默认 `pg16bench`；`bench.spec` 用它找 cgroup 限额 |
| `BENCH_DB_PORT` | 新建容器时映射到本机回环的端口，仅在容器不存在时需要 |
| `BENCH_PG_PASSWORD` | 新建容器时传给 `POSTGRES_PASSWORD`，只在运行时使用，不落日志 |
| `BENCH_API_BATCH` | 采集接口单批条数覆盖值，默认按数据量自适应（上限 25 条） |
| `BENCH_DB_CPU_CORES` | 覆盖报告里的数据库 vCPU 数；缺省读 `provision.json` |
| `BENCH_DB_MEM_MB` | 覆盖报告里的数据库内存（MiB）；缺省读 `provision.json` |
| `BENCH_DB_CPU_LABEL` | 覆盖数据库 CPU 说明；缺省读 `provision.json` 的 `db_cpu_label` |
| `BENCH_DB_OS` | 覆盖数据库系统说明；缺省读 `provision.json` 的 `db_os` |
| `BENCH_DB_SCOPE` | 覆盖资源限制说明；缺省读 `provision.json` 的 `db_scope`（容器 cgroup 限额、宿主共享） |
| `BENCH_NETWORK_PATH` | 覆盖「网络路径」说明；缺省读 `provision.json` 的 `network_path` |
| `BENCH_DB_LOCATION` | 覆盖「数据库位置」说明；缺省读 `provision.json` 的 `db_location` |

这些变量只影响报告里的环境描述与判定口径，不参与测量。优先顺序是显式 `BENCH_DB_*`、
`docs/checks/provision.json`、最后才是「未取证」；`bench.all --provision` 会先写这份取证，
所以正常复跑不需要手工声明规格。只有既没有取证文件也没有环境变量时才写「未取证」，并由
规格守卫拦住测量，不拿默认值冒充实测。连接串只在进程内使用：日志不写真实主机、账号或口令，只写 `database_name=loadbench` 这样的库名。
`docs/checks/run-all.log` 会回显 provision 打印的一行占位模板 `postgresql://postgres:<password>@<host>:<port>/loadbench`；尖括号内是占位符，不是真实值，真实连接串在日志中 0 命中。

## 起库（4 核 8 GB 容器）与规格守卫

没有现成 PG16 时，用一条命令起库；已有同名容器则复用并核对限额：

```bash
export BENCH_DB_PORT='<port>'           # 新容器指定映射端口；复用容器时填 docker port 查到的端口
export BENCH_PG_PASSWORD='<password>'   # 新建容器的 postgres 口令；复用容器时用于在运行期拼 DATABASE_URL
python -m bench.provision
```

`bench.provision` 用官方 `postgres:16` 镜像，固定 `--cpus=4 --memory=8g`、
`POSTGRES_DB=loadbench`，映射到本机回环端口，并带上本次实测的 `-c` 参数；随后轮询
`pg_isready`，把 `docker inspect` 的 NanoCpus / Memory、容器内 `cpu.max` / `memory.max`、
`pg_settings` 关键项现跑取证写入 `docs/checks/container-spec.log`，并把同一批事实写成结构化
`docs/checks/provision.json`：容器名、nano_cpus、memory_bytes、`cpu.max` / `memory.max` 原文、
PostgreSQL 版本、shared_buffers、max_connections、映射端口、`created_now`，以及
`network_path`、`db_location`、`db_scope` 三条中立描述。它只打印
`postgresql://postgres:<password>@<host>:<port>/loadbench` 这种占位形态，不打印真实口令；
`provision.json` 不含口令与连接串，只记录映射端口数值供报告取证。
容器已存在但限额不是 4 vCPU / 8 GiB 时直接报错退出；没有 Docker 时也会清晰报错（退出码 2）
并给出手动起库指引，不会静默降级。

规格守卫是 `bench.all` 的第一步：能连到 Docker 就用 `docker inspect` 核对 4 vCPU / 8 GiB；
拿不到 Docker 时，必须显式导出 `BENCH_DB_CPU_CORES=4` 和 `BENCH_DB_MEM_MB=8192`，且会打印
「spec-check ... warning=declared_by_env_without_container_evidence」的 WARN；声明成 24 核等
不符规格会直接 FAIL，不进入测量。逃生开关 `python -m bench.all --skip-spec-check` 默认关闭。

## 一键复跑

一条命令跑完取证、测量、报告、校验与截图：

```bash
export BENCH_PG_PASSWORD='<password>'   # 仅运行期使用，不落日志
export BENCH_DB_PORT='<port>'           # 容器已存在时也用它拼连接串
python -m bench.all --provision
```

`--provision` 先复用或启动 4 vCPU / 8 GiB 容器并写
`docs/checks/container-spec.log` 与 `docs/checks/provision.json`，随后：
规格守卫 → 三档测量（`bench.run`，内置六条负向）→ `bench.render` → `bench.verify` →
`pytest` → 六条负向独立复跑 → 截图。任一步非零则整体退出非零；截图失败只记 WARN，
因为无头浏览器不是基准必需。每步 EXIT 与关键行写入 `docs/checks/run-all.log`，
每个数据量的完整日志仍在 `docs/checks/bench-<数据量>.log`。

已有 `DATABASE_URL` 且容器已起好时，可只跑 `python -m bench.all`；此时环境表四项仍从
上次的 `provision.json` 读取。两条命令的分步形式（`python -m bench.provision` 再
`python -m bench.all`）等价，保留给需要单独排查看库步骤的场景。

### 可选的分步排查

```bash
# 只跑测量并渲染报告
python -m bench.run --sizes 10000,100000,500000
# 重渲染（不重跑测量）
python -m bench.render
# 报告数字与归档日志一致性
python -m bench.verify
# 单元测试
python -m pytest tests -q
# 只压采集接口、验证单批条数影响（A/B 数据来源）
python -m bench.run --sizes 100000,500000 --api-batch 50 --api-only --label batch50
# 只做规格守卫（不测量）
python -m bench.spec
# 只起库/复用并取证
python -m bench.provision
# 截图（无头浏览器；失败记 WARN）
python scripts/make_screenshots.py
```

## 测什么、怎么算

| 指标 | 口径 |
| --- | --- |
| 采集接口吞吐与 P95 | `POST /v1/events/batch`，并发 50，异步 202 应答；P95 取最近秩不插值 |
| 端到端 events/s | 该数据量的事件数除以（接收耗时 + 后台排空耗时） |
| COPY 纯写入 | 直接把 CSV `COPY` 进 `events`，无冲突处理，代表写入上限 |
| COPY + 去重入库 | `COPY` 进临时表后 `INSERT ... SELECT ... ON CONFLICT DO NOTHING`，代表真实链路；另按 5 万行分片重复执行，逐片墙钟计时给出 P50/P95/P99；10,000 条只有 1 个分片，P50/P95/P99 相同，属于小样本 |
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
- `docs/checks/bench-run.log`：本次全量复跑的完整控制台输出（三个数据量 + 负向用例）。
- `docs/checks/run-all.log`：`python -m bench.all` 各步（加 `--provision` 时 8 步：provision、spec-check、run、render、verify、pytest、negative、screenshots）的 EXIT、耗时与关键输出，末行 `run-all: PASS`。
- `docs/checks/spec-check.log`：规格守卫的逐行判定（容器限额或环境变量声明）。
- `docs/checks/spec-check-24core.log`、`spec-check-fallback.log`、`provision-nodocker.log`：24 核声明 FAIL、无容器 4/8 WARN、无 Docker EXIT=2 的真实输出。
- `docs/checks/container-spec.log`：`bench.provision` 现跑的容器 CPU / 内存限额、`pg_settings` 与数据库版本取证。
- `docs/checks/provision.json`：同一批事实的结构化版本，报告环境表四项（CPU、资源限制、网络路径、数据库位置）优先读它；不含口令与连接串。
- `docs/checks/env.log`：环境探测原始输出，含数据库版本、关键参数与本次实测的往返 P50/P95。
- `docs/checks/bench-negative.log`：负向用例的期望值与实测值。
- `docs/checks/metrics.json`：报告与日志共用的指标源。
- `docs/checks/verify-report.log`：`python -m bench.verify` 的比对结论。
- `docs/checks/tune-*.log`：单批条数 A/B 与重复运行区间的日志（报告「调优 A/B 实测」一节的数据来源）。
- `docs/checks/bench-report.png`、`docs/checks/bench-run-terminal.png`：报告与复跑输出的截图，
  内容与同名日志逐字一致。
- `docs/bench-report-2vcpu.md`：上一轮 2 vCPU 云实例报告原文，只作平台规格对照，不参与本仓库判定。

## 对接点

本单不依赖其他工单，采集接口自带校验与写入。真实系统里有两处需要替换：

- `org_id`、`site_id`、`contact_id` 目前是基准内部的固定 UUID，生产环境由会员数据中台与
  CRM 提供，写入前应校验归属关系（本基准不依赖这两张表，也不需要它们的接口）。
- 鉴权与限流：采集接口在本基准里没有鉴权，生产环境需按会员端与小程序端的令牌方案接入，
  并在网关层做单组织速率限制。

## 已知缺口

- 测试平台是 Docker 容器，cgroup 限额 4 vCPU / 8 GiB，与订单目标规格一致；但宿主机 CPU 型号、
  内存带宽与存储介质与真实目标机不同，容器还受 cgroup 调度影响。接口 P95 与日汇总按绝对阈值
  判定，入库吞吐同时给绝对值与 ÷4 核的核归一，两种口径都在报告里逐数据量给出。本次平台规格
  与订单一致，差异只在宿主机型号、内存带宽与存储介质；对数字敏感时仍建议在真实目标机复跑同一条命令。
- 采集接口 P95 对单批条数敏感（默认单批 25 条）：每个请求要在事件循环里解析并校验整批对象，
  50 并发下排队明显。实测区间见报告「调优 A/B 实测」，生产环境应把校验移出事件循环或改用
  更快的 JSON 解析，并按实测区间选批量。
- 分区表无法建立跨分区的全局唯一约束，幂等键实际是 `(org_id, event_id, occurred_at)`；
  客户端重试若改写 `occurred_at` 会重复入库，生产环境应补一张全局去重表。
- 后台写入只有一个 worker，除积压上限外没有额外流控；接收远快于写入时积压体现为
  内存增长与排空时间。
- 同一环境重复运行时接口 P95 与 COPY 吞吐波动明显，接口 P95 在阈值附近可相差近一倍；
  报告只保留最后一次完整运行，阈值附近的结论按区间看。未覆盖崩溃恢复、主备切换、长事务等运维场景。
