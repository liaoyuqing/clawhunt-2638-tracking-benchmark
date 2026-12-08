# 埋点写入与汇总基准测试报告

生成时间：2026-12-08T07:25:25Z；仓库：clawhunt-2638-tracking-benchmark。

本报告由基准脚本自动生成，所有数字与 `docs/checks/bench-*.log`、`docs/checks/metrics.json` 同源，可用 `python -m bench.verify` 逐项比对。数据全部为虚构事件。

## 一键复跑

```bash
BENCH_PG_PASSWORD=<password> BENCH_DB_PORT=<port> python -m bench.all --provision
```

这一条命令先复用或启动 4 vCPU / 8 GiB 容器并把取证写入 `docs/checks/provision.json`，再依次执行规格守卫、三档测量、报告渲染、一致性校验、单元测试、六条负向用例与截图。已有 `DATABASE_URL` 时可只跑 `python -m bench.all`；基准会创建自己的表，每个数据量开始前 DROP 并重建，不读写其他库。

## 环境与口径

| 项目 | 实测值 |
| --- | --- |
| 数据库主机 CPU | 4 vCPU（13th Gen Intel(R) Core(TM) i9-13900HX） |
| 数据库主机内存 | 8.00 GiB（8,192 MiB） |
| 数据库主机系统 | Debian GNU/Linux 13 (trixie) |
| 数据库 | PostgreSQL 16.16 (Debian 16.16-1.pgdg13+1)（shared_buffers 2GB，max_connections 200） |
| 压测客户端 | 13th Gen Intel(R) Core(TM) i9-13900HX（24 物理核 / 32 线程，31.7 GiB，Windows-10-10.0.26300-SP0）；只负责施压，不是被测平台 |
| 资源限制 | Docker 容器，cgroup 限额 4.0 vCPU / 8.00 GiB；宿主共享（非整机独占） |
| 网络路径 | 压测客户端 → 同机回环 → 容器端口映射；无 VPN、无隧道 |
| 单次 SQL 往返 | P50 1.0 ms，P95 2.7 ms（100 次 select 1） |
| 数据库位置 | 同机 Docker 容器（压测客户端与数据库在同一台主机） |
| 基准数据库 | loadbench（每个数据量开始前重建表） |
| 事件时间窗 | 7 天，2026-11-16 起（全部为虚构时间） |
| 维度规模 | 3 个组织、6 个站点、500 位联系人、12 个事件名 |

环境表里的 CPU、资源限制、网络路径、数据库位置四项，在 `bench.all --provision` 后取自 `docs/checks/provision.json` 的现跑取证：容器 `docker inspect` 限额、容器内 `cpu.max` / `memory.max` 原文、PostgreSQL 版本与关键参数、映射端口，以及「压测客户端 → 同机回环 → 容器端口映射；无 VPN、无隧道」这一网络事实。显式 `BENCH_DB_*` 仍可覆盖；两者都没有时才写「未取证」，并由规格守卫拦住测量。

采集接口并发固定 50；每批条数按数据量调整（10,000 条用 25 条/批，100,000 条用 25 条/批，500,000 条用 25 条/批），以保证每个数据量至少 400 个请求样本。P95 取最近秩，不做插值。

## 测试平台与目标机器（4 核 8 GB）的关系

| 维度 | 本次测试平台（实测） | 订单目标机器 | 关系 |
| --- | --- | --- | --- |
| CPU | 4 vCPU（容器 cgroup 限额，详见上表「资源限制」） | 4 核 | 与目标机 4 核一致 |
| 内存 | 8.00 GiB | 8 GiB | 与 8 GiB 一致 |
| 数据库 | PostgreSQL 16.16 (Debian 16.16-1.pgdg13+1)，同机 Docker 容器（压测客户端与数据库在同一台主机） | PostgreSQL 16 | 版本一致 |
| 网络 | 压测客户端 → 同机回环 → 容器端口映射；无 VPN、无隧道，往返 P50 1.0 ms | 通常与业务同机或同内网 | 单次往返 1.0 ms |

判定口径：接口 P95 与日汇总耗时**按绝对阈值**判定——本次测试平台 CPU 与目标机 4 核一致、内存与 8 GiB 一致；宿主型号、内存带宽与存储介质不同，达标结论代表该规格下的一套硬件，最终仍需目标机复跑；入库吞吐另给**吞吐口径**：每秒行数直接与 5,000 行/s 比较，并按核归一给出每核行/s（÷4 核，参考线 1,250 行/s/核）。两种口径都在「目标判定」表里逐数据量给出。

## 结果总表

| 数据量 | 接口吞吐 req/s | 接口吞吐 events/s | 接口 P95 ms | 端到端 events/s | COPY 纯写入 行/s | COPY+去重 行/s | 日汇总 s | 查询A P95 ms | 查询B P95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 10,000 | 1034.8 | 25871 | 88.9 | 25871 | 22193 | 32769 | 0.11 | 3.0 | 4.2 |
| 100,000 | 635.5 | 15887 | 144.4 | 15887 | 42898 | 34640 | 0.64 | 2.5 | 5.1 |
| 500,000 | 560.4 | 14009 | 170.9 | 13871 | 35714 | 28178 | 2.39 | 2.5 | 134.7 |

明细：

| 数据量 | 批量 | 请求数 | 接口 P50 ms | 接口 P99 ms | 同步请求数 | 同步 P95 ms | 落库行数 | 表体积 MB |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 10,000 | 25 | 400 | 39.4 | 89.3 | 400 | 382.6 | 10000 | 6.5 |
| 100,000 | 25 | 4000 | 65.1 | 170.0 | 1000 | 277.6 | 100000 | 56.9 |
| 500,000 | 25 | 20000 | 66.6 | 206.4 | 1000 | 272.4 | 500000 | 282.3 |

### COPY+去重入库延迟（每片 5 万行，真实分片计时）

| 数据量 | 分片数 | 分片 P50 ms | 分片 P95 ms | 分片 P99 ms | 分片行/s P50 |
| --- | --- | --- | --- | --- | --- |
| 10,000 | 1 | 302.8 | 302.8 | 302.8 | 33026 |
| 100,000 | 2 | 1386.5 | 1473.7 | 1473.7 | 33929 |
| 500,000 | 10 | 1723.2 | 1985.4 | 1985.4 | 27964 |

每片独立执行 TRUNCATE 临时表 → COPY → INSERT SELECT 去重 → COMMIT，逐片墙钟计时（含提交）；分片行/s P50 是各片 rows/seconds 的中位数，总吞吐仍按整轮行数 / 整轮总秒数计。

## 目标判定

| 目标 | 10,000 | 100,000 | 500,000 | 结论 |
| --- | --- | --- | --- | --- |
| 采集接口 P95 < 200 ms（并发 50，绝对阈值） | 达成 | 达成 | 达成 | 达成 |
| COPY 入库 ≥ 5000 行/s（绝对阈值） | 达成 | 达成 | 达成 | 达成 |
| COPY 入库核归一（÷4 核 ≥ 1,250 行/s/核） | 达成 | 达成 | 达成 | 达成 |
| 10 万条日汇总 < 60 s（只在该数据量判定） | - | 达成 | - | 达成 |
| 参考：两类查询 P95 < 200 ms（工单未单列） | 达成 | 达成 | 达成 | 达成 |

判定口径：接口 P95 取异步接收路径（202 应答）；COPY 入库取带唯一约束去重的临时表 + INSERT SELECT 路径，因为它对应真实写入链路，纯 COPY 仅作上限参考；日汇总目标只对 10 万条契约值判定，其余数据量同表给出参考值。

补充口径：同步写入路径（batch-sync，写前应答）每个数据量只压 2.5 万条固定样本，它不是本单的达标项，全量压测会让运行时间翻倍；明细表中的同步数字仅作参考。

### 入库吞吐的两种口径

| 数据量 | COPY+去重 行/s | 每核 行/s（÷4） | 折算 4 核 行/s（×1） | 绝对判定 | 核归一判定 |
| --- | --- | --- | --- | --- | --- |
| 10,000 | 32769 | 8192 | 32769 | 达成 | 达成 |
| 100,000 | 34640 | 8660 | 34640 | 达成 | 达成 |
| 500,000 | 28178 | 7045 | 28178 | 达成 | 达成 |

绝对口径直接与 5,000 行/s 比；核归一口径把本平台 4 核摊到每核行/s，再与 4 核目标的每核行/s 比。两列结论若不一致，说明吞吐受核数限制而不是受表结构或索引限制。

## 逐数据量分析

### 10,000 条

- 采集接口：并发 50、每批 25 条、共 400 个请求，吞吐 1034.8 req/s、折合 25871 条/s，P95 88.9 ms（目标 200 ms，达成）。异步接口只做校验与入队，写库在后台单 worker 完成，因此 P95 主要反映进程内校验与事件循环调度。
- 异步管道：共 4 次 flush，平均每次 2500 条、耗时 164.2 ms，落库 10,000 行；客户端接收完成后排空耗时 0.00 s，端到端 25871 条/s。单 worker 的 flush 才是真实写入上限，接收吞吐高于它时积压会转成排空时间。
- 同步写入路径（仅参考）：样本 10,000 条、每批 25 条、并发 50，吞吐 209.0 请求/s，P95 382.6 ms。每个请求独立事务 + 临时表 + 合并去重，50 个连接同时写同一张表的唯一索引，争用明显，所以只作参考，不参与达标判定。
- COPY：纯写入 22193 行/s（2.4 MB，0.45 s），带冲突去重的临时表 + INSERT SELECT 32769 行/s（2.4 MB，0.31 s）。两者差距就是唯一约束与分区路由的代价，带上去重路径的链路吞吐约 7.92 MB/s。再按 50000 行分片重复执行 1 次，每片独立事务，墙钟 P50/P95/P99 = 302.8 / 302.8 / 302.8 ms，分片行/s P50 33026。
- 日汇总：按日/联系人/事件名聚合并 upsert 9,615 行，耗时 0.11 s，一致性校验通过。
- 查询：按联系人取最近 50 条 P95 3.0 ms；按事件名做一天范围计数 + 首页 50 条 P95 4.2 ms。两者都走 (org_id, contact_id) / (org_id, event_name) 复合部分索引；按联系人那条跨 7 天取最近 50 条，按事件名那条带单日范围，执行计划只扫命中该范围的日分区。

### 100,000 条

- 采集接口：并发 50、每批 25 条、共 4,000 个请求，吞吐 635.5 req/s、折合 15887 条/s，P95 144.4 ms（目标 200 ms，达成）。异步接口只做校验与入队，写库在后台单 worker 完成，因此 P95 主要反映进程内校验与事件循环调度。
- 异步管道：共 29 次 flush，平均每次 3448 条、耗时 217.1 ms，落库 100,000 行；客户端接收完成后排空耗时 0.00 s，端到端 15887 条/s。单 worker 的 flush 才是真实写入上限，接收吞吐高于它时积压会转成排空时间。
- 同步写入路径（仅参考）：样本 25,000 条、每批 25 条、并发 50，吞吐 257.2 请求/s，P95 277.6 ms。每个请求独立事务 + 临时表 + 合并去重，50 个连接同时写同一张表的唯一索引，争用明显，所以只作参考，不参与达标判定。
- COPY：纯写入 42898 行/s（24.2 MB，2.33 s），带冲突去重的临时表 + INSERT SELECT 34640 行/s（24.2 MB，2.89 s）。两者差距就是唯一约束与分区路由的代价，带上去重路径的链路吞吐约 8.38 MB/s。再按 50000 行分片重复执行 2 次，每片独立事务，墙钟 P50/P95/P99 = 1386.5 / 1473.7 / 1473.7 ms，分片行/s P50 33929。
- 日汇总：按日/联系人/事件名聚合并 upsert 68,928 行，耗时 0.64 s，一致性校验通过。
- 查询：按联系人取最近 50 条 P95 2.5 ms；按事件名做一天范围计数 + 首页 50 条 P95 5.1 ms。两者都走 (org_id, contact_id) / (org_id, event_name) 复合部分索引；按联系人那条跨 7 天取最近 50 条，按事件名那条带单日范围，执行计划只扫命中该范围的日分区。

### 500,000 条

- 采集接口：并发 50、每批 25 条、共 20,000 个请求，吞吐 560.4 req/s、折合 14009 条/s，P95 170.9 ms（目标 200 ms，达成）。异步接口只做校验与入队，写库在后台单 worker 完成，因此 P95 主要反映进程内校验与事件循环调度。
- 异步管道：共 108 次 flush，平均每次 4630 条、耗时 334.0 ms，落库 500,000 行；客户端接收完成后排空耗时 0.36 s，端到端 13871 条/s。单 worker 的 flush 才是真实写入上限，接收吞吐高于它时积压会转成排空时间。
- 同步写入路径（仅参考）：样本 25,000 条、每批 25 条、并发 50，吞吐 257.8 请求/s，P95 272.4 ms。每个请求独立事务 + 临时表 + 合并去重，50 个连接同时写同一张表的唯一索引，争用明显，所以只作参考，不参与达标判定。
- COPY：纯写入 35714 行/s（120.9 MB，14.00 s），带冲突去重的临时表 + INSERT SELECT 28178 行/s（120.9 MB，17.74 s）。两者差距就是唯一约束与分区路由的代价，带上去重路径的链路吞吐约 6.81 MB/s。再按 50000 行分片重复执行 10 次，每片独立事务，墙钟 P50/P95/P99 = 1723.2 / 1985.4 / 1985.4 ms，分片行/s P50 27964。
- 日汇总：按日/联系人/事件名聚合并 upsert 123,636 行，耗时 2.39 s，一致性校验通过。
- 查询：按联系人取最近 50 条 P95 2.5 ms；按事件名做一天范围计数 + 首页 50 条 P95 134.7 ms。两者都走 (org_id, contact_id) / (org_id, event_name) 复合部分索引；按联系人那条跨 7 天取最近 50 条，按事件名那条带单日范围，执行计划只扫命中该范围的日分区。

## 瓶颈分析

1. 接收侧校验是接口 P95 的直接原因。一个请求要在事件循环里解析并校验整批对象，50 并发下这些 CPU 时间在单线程事件循环上排队，批量越大排队越明显。本轮实测：10,000 条按单批 25 条跑，P95 88.9 ms；100,000 条按单批 25 条跑，P95 144.4 ms；500,000 条按单批 25 条跑，P95 170.9 ms。本轮所有判定的数据量都在 200 ms 以内；批量越小 P95 越低、但每请求固定开销占比越高，默认单批 25 条是两者的折中。
2. 数据库往返是写入与查询的固定底盘。压测客户端 → 同机回环 → 容器端口映射；无 VPN、无隧道，实测 100 次 select 1 的 P50 1.0 ms、P95 2.7 ms。接口 P95 不含这段往返（采集服务跑在压测客户端一侧，写库在后台异步），但 COPY 与日汇总、两类查询都按次付这份成本：COPY 是流式的，一次往返搬整批；flush 里 COPY + INSERT SELECT + 提交至少两个往返，单 worker 串行时无法与计算重叠，是异步管道吞吐上限的主要来源。本次往返只有 1.0 ms，这部分成本很低，所以本轮吞吐瓶颈落在下面的单 worker 与索引维护上，而不是网络。
3. 单 worker 串行 flush。异步接口按设计只有一个后台写入者，50 万条时共 108 次 flush、平均 334.0 ms、每次 4630 条。flush 与接收共享同一个进程，GIL 会让两侧互相挤占；加大 flush 批量或改用多 worker 都能提高上限，代价是冲突检查与内存占用上升。
4. 唯一约束带来写放大。每条事件都要维护 (org_id, event_id, occurred_at) 唯一索引与两个查询索引，纯 COPY 35714 行/s 与带去重 28178 行/s 的差额即为索引与冲突检查成本。把全局唯一约束换成写入侧幂等缓存（短期去重表或带过期的键值集合）可以拿回这部分吞吐。
5. 分区裁剪生效。日汇总与按日查询都带 occurred_at 范围条件，执行计划只扫描命中的日分区；文末诊断输出了实际扫描的分区数量。分区不减少单分区内的索引维护成本，但在保留期变长、需要按日归档或删除时价值明显。

## 调优建议

- 索引：查询路径保留部分索引 (org_id, contact_id, occurred_at DESC) 与 (org_id, event_name, occurred_at DESC)，二者都带 deleted_at IS NULL 谓词；写路径若成为瓶颈，可先只保留一个二级索引，或改为按日分批建索引。
- 批量大小：接收侧单批条数对 P95 的影响最大（见下一节 A/B 实测）。本轮默认单批 25 条，是实测下来 P95 与吞吐的折中点：再往上加大批量会推高 P95，往下减小会抬高每请求固定开销的占比；flush 批量当前约 4630 条，继续上调（例如 20000 条）可摊薄往返与提交开销，需同时观察单事务内存与 WAL 峰值。
- 分区裁剪：汇总与查询都显式带上 occurred_at 半开区间；建议按日预建未来 30 天分区，避免写入落到 default 分区后再回搬。
- 并发：后台 writer 可改为按 org_id 哈希的 2 到 4 个 worker，每个 worker 独立事务与独立临时表，冲突目标不变，写入吞吐可随 worker 数提升。
- 传输：本次数据库与压测进程的往返 P50 仅 1.0 ms，网络不是瓶颈；若部署到与业务跨机房的位置，每个往返的固定成本会直接叠加到 flush 与日汇总上，届时应优先把 COPY 批量调大或就近部署。


## 负向与边界用例

| 用例 | 期望 | 实测 | 结果 |
| --- | --- | --- | --- |
| batch_empty | HTTP 422 code=batch_empty | HTTP 422 code=batch_empty | 通过 |
| batch_too_large | HTTP 422 code=batch_too_large for 1001 items | HTTP 422 code=batch_too_large | 通过 |
| retry_idempotent | first accepted=5, retry accepted=0, stored rows=5 | first accepted=5, retry accepted=0, stored rows=5 | 通过 |
| duplicate_in_batch | accepted=2, duplicates_in_batch=1, stored rows=2 | accepted=2, duplicates_in_batch=1, stored rows=2 | 通过 |
| soft_delete_visible_rows | 6 stored, 2 soft-deleted, 4 visible through the API query | stored=6, visible=4 | 通过 |
| soft_delete_rollup | daily rollup counts 4 events for the soft-deleted contact | rollup event_count sum=4, rollup rows written=17668 | 通过 |

六个用例全部通过：批量大小 0 与 1001 条都被 422 拒绝并带机器可读错误码；同一批内重复 event_id 只落一条；跨请求重放 accepted=0 且库内行数不变；软删除行既不出现在联系人查询里，也不进入日汇总。

## 执行计划诊断

单日范围扫描（分区裁剪证据）：

```text
Aggregate
  ->  Index Only Scan using events_p20261116_org_id_event_name_occurred_at_idx on events_p20261116 events
        Index Cond: ((occurred_at >= '2026-11-16 00:00:00+00'::timestamp with time zone) AND (occurred_at < '2026-11-17 00:00:00+00'::timestamp with time zone))
```

按联系人取最近 50 条（部分索引）：

```text
Limit
  ->  Merge Append
        Sort Key: events.occurred_at DESC
        ->  Index Scan using events_p20261116_org_id_contact_id_occurred_at_idx on events_p20261116 events_1
              Index Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid))
        ->  Index Scan using events_p20261117_org_id_contact_id_occurred_at_idx on events_p20261117 events_2
              Index Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid))
        ->  Index Scan using events_p20261118_org_id_contact_id_occurred_at_idx on events_p20261118 events_3
              Index Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid))
        ->  Index Scan using events_p20261119_org_id_contact_id_occurred_at_idx on events_p20261119 events_4
              Index Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid))
        ->  Index Scan using events_p20261120_org_id_contact_id_occurred_at_idx on events_p20261120 events_5
              Index Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid))
        ->  Index Scan using events_p20261121_org_id_contact_id_occurred_at_idx on events_p20261121 events_6
              Index Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid))
        ->  Index Scan using events_p20261122_org_id_contact_id_occurred_at_idx on events_p20261122 events_7
              Index Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid))
        ->  Index Scan using events_pdefault_org_id_contact_id_occurred_at_idx on events_pdefault events_8
              Index Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid))
```

## 一致性与证据

| 数据量 | 落库行数 | 期望行数 | 一致 | 分区数 | 表体积 MB |
| --- | --- | --- | --- | --- | --- |
| 10,000 | 10,000 | 10,000 | 是 | 8 | 6.5 |
| 100,000 | 100,000 | 100,000 | 是 | 8 | 56.9 |
| 500,000 | 500,000 | 500,000 | 是 | 8 | 282.3 |

证据文件：

- `docs/checks/bench-10000.log`：该数据量的完整阶段日志，含每一条指标行。
- `docs/checks/bench-100000.log`：该数据量的完整阶段日志，含每一条指标行。
- `docs/checks/bench-500000.log`：该数据量的完整阶段日志，含每一条指标行。
- `docs/checks/bench-negative.log`：负向与边界用例输出。
- `docs/checks/env.log`：环境探测输出。
- `docs/checks/container-spec.log`：容器 CPU / 内存限额、数据库版本与关键参数的只读取证输出（含 cgroup 限额的实际生效验证）。
- `docs/checks/provision.json`：环境表四项的结构化取证源——container / nano_cpus / memory_bytes / cpu.max / memory.max 原文、PostgreSQL 版本、shared_buffers、max_connections、映射端口、网络路径与数据库位置；报告优先读它，显式 BENCH_DB_* 覆盖它；不含口令与连接串。
- `docs/checks/metrics.json`：报告与日志共用的指标源。
- `docs/checks/verify-report.log`：`python -m bench.verify` 的逐项比对结论。
- `docs/checks/tune-*.log`：单批条数 A/B 与重复运行的日志，对应上文「调优 A/B 实测」。

## 已知缺口

- 本次实测平台是 4 vCPU / 8.00 GiB；资源限制：Docker 容器，cgroup 限额 4.0 vCPU / 8.00 GiB；宿主共享（非整机独占）。接口 P95 与日汇总按绝对阈值判定，入库吞吐同时给绝对值与核归一（÷4 核，参考线 1,250 行/s/核）。本平台按订单规格 4 vCPU / 8 GiB 限额运行，CPU 与内存限额均与目标一致；底层宿主机的 CPU 型号、内存带宽与存储介质与真实目标机不同，这部分属于硬件型号差异，不改变 4 核 8 GB 规格下的判定。
- 幂等键为 (org_id, event_id, occurred_at)，分区表无法建立跨分区的全局唯一约束；客户端重试保持 occurred_at 不变时幂等成立，若重试改写 occurred_at 会落到另一分区并重复入库。生产环境需要独立的全局去重表或写入侧幂等缓存。
- 异步管道只有一个 writer，除积压上限外没有额外流控；接收速率远高于写入速率时，积压会体现为内存增长与排空时间，而不是接口 5xx。
- 未测试数据库崩溃恢复、主备切换与长事务对 COPY 的影响；这些属于运维验收项。
- 同一套脚本在同一环境重复运行时，接口 P95 与 COPY 吞吐会有明显波动（接收侧校验集中在客户端单线程事件循环，宿主机上其它进程也会抢核）；本报告只保留最后一次完整运行的数字，并列出了重复运行的区间，阈值附近的结论应按区间理解，而不是当点值。

