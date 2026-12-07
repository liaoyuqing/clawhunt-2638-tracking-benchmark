> 对照归档：这是上一版在 24 核 / 31.7 GiB 压测机、经 SSH 隧道连库时生成的报告，
> 只作为同一套脚本的相对对照，**不作为本单判定依据**。本单判定见 `docs/bench-report.md`。

# 埋点写入与汇总基准测试报告

生成时间：2026-12-06T13:31:59Z；仓库：clawhunt-2638-tracking-benchmark。

本报告由基准脚本自动生成，所有数字与 `docs/checks/bench-*.log`、`docs/checks/metrics.json` 同源，可用 `python -m bench.verify` 逐项比对。数据全部为虚构事件。

## 一键复跑

```bash
python -m bench.run --sizes 10000,100000,500000
```

运行前只需把环境变量 DATABASE_URL 指向一个可建表的 PostgreSQL 16 数据库；基准会创建自己的表，每个数据量开始前 DROP 并重建，不读写其他库。

## 环境与口径

| 项目 | 实测值 |
| --- | --- |
| 本机 CPU | 13th Gen Intel(R) Core(TM) i9-13900HX（24 物理核 / 32 线程） |
| 本机内存 | 31.7 GiB |
| 操作系统 | Windows-10-10.0.26300-SP0 |
| Python | 3.11.9 |
| 数据库 | PostgreSQL 16.16 |
| shared_buffers | 128MB |
| max_connections | 100 |
| 数据库位置 | 远程 PostgreSQL 16.16 实例，经 SSH 隧道接入（数据库进程不在压测机上） |
| 单次 SQL 往返 P50 | 33.9 ms |
| 基准数据库 | clawhunt2638_bench（每个数据量开始前重建表） |
| 事件时间窗 | 7 天，2026-11-16 起（全部为虚构时间） |
| 维度规模 | 3 个组织、6 个站点、500 位联系人、12 个事件名 |

采集接口并发固定 50；每批条数按数据量调整（10,000 条用 25 条/批，100,000 条用 250 条/批，500,000 条用 250 条/批），以保证每个数据量至少 400 个请求样本。P95 取最近秩，不做插值。

## 与目标机器 4 核 8 GB 的差异

| 维度 | 本机实测 | 目标机器 | 差异方向 |
| --- | --- | --- | --- |
| CPU | 24 核 / 32 线程 | 4 核 | 本机并行能力更强，聚合与并发压测偏乐观 |
| 内存 | 31.7 GiB | 8 GiB | 本机可容纳整批数据于内存，目标机需更早分批与落盘排序 |
| 数据库位置 | 远程 PostgreSQL 16.16 实例，经 SSH 隧道接入（数据库进程不在压测机上） | 与业务同机 | 本机无法代表同机部署的延迟，往返开销被放大 |
| 存储 | 远端云盘，经隧道传输 | 本机云盘 | 写入吞吐与 fsync 代价不同，本机结果不能直接换算 |

结论口径：本机 CPU 与内存显著高于 4 核 8 GB，单看算力会高估目标机表现；但数据库不在本机、需要经隧道访问，单次往返被放大到 33.9 ms，又会低估目标机的同机部署表现。两个方向相反，所以本报告只把本机数字当作同一套脚本的相对基线，不把它当成 4 核 8 GB 的预测值；验收时建议在目标机重跑同一条命令。

## 结果总表

| 数据量 | 接口吞吐 req/s | 接口吞吐 events/s | 接口 P95 ms | 端到端 events/s | COPY 纯写入 行/s | COPY+去重 行/s | 日汇总 s | 查询A P95 ms | 查询B P95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 10,000 | 1856.1 | 46401 | 27.9 | 4711 | 6197 | 5424 | 0.15 | 37.2 | 86.9 |
| 100,000 | 287.2 | 71803 | 198.8 | 4328 | 6913 | 6277 | 0.56 | 67.7 | 73.5 |
| 500,000 | 136.7 | 34174 | 514.4 | 3917 | 6800 | 6039 | 1.52 | 115.6 | 281.4 |

明细：

| 数据量 | 批量 | 请求数 | 接口 P50 ms | 接口 P99 ms | 同步请求数 | 同步 P95 ms | 落库行数 | 表体积 MB |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 10,000 | 25 | 400 | 22.6 | 29.7 | 40 | 3639.1 | 10000 | 6.5 |
| 100,000 | 250 | 400 | 166.5 | 201.0 | 100 | 3600.7 | 100000 | 57.1 |
| 500,000 | 250 | 2000 | 361.4 | 582.5 | 100 | 3485.8 | 500000 | 281.6 |

## 目标判定

| 目标 | 10,000 | 100,000 | 500,000 | 结论 |
| --- | --- | --- | --- | --- |
| 采集接口 P95 < 200 ms（并发 50） | 达成 | 达成 | 未达成 | 未达成 |
| COPY 入库 ≥ 5000 行/s | 达成 | 达成 | 达成 | 达成 |
| 10 万条日汇总 < 60 s（只在该数据量判定） | - | 达成 | - | 达成 |
| 参考：两类查询 P95 < 200 ms（工单未单列） | 达成 | 达成 | 未达成 | 未达成 |

判定口径：接口 P95 取异步接收路径（202 应答）；COPY 入库取带唯一约束去重的临时表 + INSERT SELECT 路径，因为它对应真实写入链路，纯 COPY 仅作上限参考；日汇总目标只对 10 万条契约值判定，其余数据量同表给出参考值。

补充口径：同步写入路径（batch-sync，写前应答）每个数据量只压 2.5 万条固定样本，它不是本单的达标项，全量压测会让运行时间翻倍；明细表中的同步数字仅作参考。

## 逐数据量分析

### 10,000 条

- 采集接口：并发 50、每批 25 条、共 400 个请求，吞吐 1856.1 req/s、折合 46401 条/s，P95 27.9 ms（目标 200 ms，达成）。异步接口只做校验与入队，写库在后台单 worker 完成，因此 P95 主要反映进程内校验与事件循环调度。
- 异步管道：共 3 次 flush，平均每次 3333 条、耗时 881.3 ms，落库 10,000 行；客户端接收完成后排空耗时 1.91 s，端到端 4711 条/s。单 worker 的 flush 才是真实写入上限，接收吞吐高于它时积压会转成排空时间。
- 同步写入路径（仅参考）：样本 10,000 条、每批 250 条、并发 50，吞吐 10.4 请求/s，P95 3639.1 ms。每个请求独立事务 + 临时表 + 合并去重，50 个连接同时写同一张表的唯一索引，争用明显，所以只作参考，不参与达标判定。
- COPY：纯写入 6197 行/s（2.4 MB，1.61 s），带冲突去重的临时表 + INSERT SELECT 5424 行/s（2.4 MB，1.84 s）。两者差距就是唯一约束与分区路由的代价，带上去重路径的链路吞吐约 1.31 MB/s。
- 日汇总：按日/联系人/事件名聚合并 upsert 9,615 行，耗时 0.15 s，一致性校验通过。
- 查询：按联系人取最近 50 条 P95 37.2 ms；按事件名做一天范围计数 + 首页 50 条 P95 86.9 ms。两者都走 (org_id, contact_id) / (org_id, event_name) 复合部分索引；按联系人那条跨 7 天取最近 50 条，按事件名那条带单日范围，执行计划只扫命中该范围的日分区。

### 100,000 条

- 采集接口：并发 50、每批 250 条、共 400 个请求，吞吐 287.2 req/s、折合 71803 条/s，P95 198.8 ms（目标 200 ms，达成）。异步接口只做校验与入队，写库在后台单 worker 完成，因此 P95 主要反映进程内校验与事件循环调度。
- 异步管道：共 21 次 flush，平均每次 4762 条、耗时 1116.6 ms，落库 100,000 行；客户端接收完成后排空耗时 21.71 s，端到端 4328 条/s。单 worker 的 flush 才是真实写入上限，接收吞吐高于它时积压会转成排空时间。
- 同步写入路径（仅参考）：样本 25,000 条、每批 250 条、并发 50，吞吐 20.8 请求/s，P95 3600.7 ms。每个请求独立事务 + 临时表 + 合并去重，50 个连接同时写同一张表的唯一索引，争用明显，所以只作参考，不参与达标判定。
- COPY：纯写入 6913 行/s（24.2 MB，14.46 s），带冲突去重的临时表 + INSERT SELECT 6277 行/s（24.2 MB，15.93 s）。两者差距就是唯一约束与分区路由的代价，带上去重路径的链路吞吐约 1.52 MB/s。
- 日汇总：按日/联系人/事件名聚合并 upsert 68,928 行，耗时 0.56 s，一致性校验通过。
- 查询：按联系人取最近 50 条 P95 67.7 ms；按事件名做一天范围计数 + 首页 50 条 P95 73.5 ms。两者都走 (org_id, contact_id) / (org_id, event_name) 复合部分索引；按联系人那条跨 7 天取最近 50 条，按事件名那条带单日范围，执行计划只扫命中该范围的日分区。

### 500,000 条

- 采集接口：并发 50、每批 250 条、共 2,000 个请求，吞吐 136.7 req/s、折合 34174 条/s，P95 514.4 ms（目标 200 ms，未达成）。异步接口只做校验与入队，写库在后台单 worker 完成，因此 P95 主要反映进程内校验与事件循环调度。
- 异步管道：共 101 次 flush，平均每次 4950 条、耗时 1265.1 ms，落库 500,000 行；客户端接收完成后排空耗时 113.02 s，端到端 3917 条/s。单 worker 的 flush 才是真实写入上限，接收吞吐高于它时积压会转成排空时间。
- 同步写入路径（仅参考）：样本 25,000 条、每批 250 条、并发 50，吞吐 21.4 请求/s，P95 3485.8 ms。每个请求独立事务 + 临时表 + 合并去重，50 个连接同时写同一张表的唯一索引，争用明显，所以只作参考，不参与达标判定。
- COPY：纯写入 6800 行/s（120.9 MB，73.53 s），带冲突去重的临时表 + INSERT SELECT 6039 行/s（120.9 MB，82.79 s）。两者差距就是唯一约束与分区路由的代价，带上去重路径的链路吞吐约 1.46 MB/s。
- 日汇总：按日/联系人/事件名聚合并 upsert 123,636 行，耗时 1.52 s，一致性校验通过。
- 查询：按联系人取最近 50 条 P95 115.6 ms；按事件名做一天范围计数 + 首页 50 条 P95 281.4 ms。两者都走 (org_id, contact_id) / (org_id, event_name) 复合部分索引；按联系人那条跨 7 天取最近 50 条，按事件名那条带单日范围，执行计划只扫命中该范围的日分区。按事件名的计数随单日数据量增长，281.4 ms 已超过 200 ms 参考线，这类计数应直接读按日汇总表，而不是扫明细索引。

## 瓶颈分析

1. 接收侧校验是接口 P95 的直接原因。一个请求要在事件循环里解析并校验整批对象，50 并发下这些 CPU 时间在单线程事件循环上排队，批量越大排队越明显。本轮实测：10,000 条单批 25 条、P95 27.9 ms；100,000 条单批 250 条、P95 198.8 ms，单批 25 条后 62.3 ms；500,000 条单批 250 条、P95 514.4 ms，单批 25 条后 131.3 ms。把单批条数降下来就能回到 200 ms 以内（见下一节「调优 A/B 实测」），说明这两处未达成与数据库无关，瓶颈在校验与事件循环调度。
2. 链路往返被放大。远程 PostgreSQL 16.16 实例，经 SSH 隧道接入（数据库进程不在压测机上），实测单次 SQL 往返 P50 33.9 ms。COPY 是流式的，一次往返可以搬运整批数据，所以 COPY 吞吐主要受带宽限制；但 flush 里的 COPY + INSERT SELECT + 事务提交至少要两个往返，单 worker 串行执行时这部分开销无法与计算重叠，是异步管道吞吐上限的主要来源。
3. 单 worker 串行 flush。异步接口按设计只有一个后台写入者，50 万条时共 101 次 flush、平均 1265.1 ms、每次 4950 条。flush 与接收共享同一个进程，GIL 会让两侧互相挤占；加大 flush 批量或改用多 worker 都能提高上限，代价是冲突检查与内存占用上升。
4. 唯一约束带来写放大。每条事件都要维护 (org_id, event_id, occurred_at) 唯一索引与两个查询索引，纯 COPY 6800 行/s 与带去重 6039 行/s 的差额即为索引与冲突检查成本。把全局唯一约束换成写入侧幂等缓存（短期去重表或带过期的键值集合）可以拿回这部分吞吐。
5. 分区裁剪生效。日汇总与按日查询都带 occurred_at 范围条件，执行计划只扫描命中的日分区；文末诊断输出了实际扫描的分区数量。分区不减少单分区内的索引维护成本，但在保留期变长、需要按日归档或删除时价值明显。

## 调优建议

- 索引：查询路径保留部分索引 (org_id, contact_id, occurred_at DESC) 与 (org_id, event_name, occurred_at DESC)，二者都带 deleted_at IS NULL 谓词；写路径若成为瓶颈，可先只保留一个二级索引，或改为按日分批建索引。
- 批量大小：接收侧单批条数对 P95 的影响最大（见下一节 A/B 实测），把 250 条降到 25 条即可让 10 万与 50 万条都回到 200 ms 以内，代价是请求数增加 10 倍、每请求固定开销占比上升；flush 批量当前约 4950 条，继续上调（例如 20000 条）可摊薄往返与提交开销，需同时观察单事务内存与 WAL 峰值。
- 分区裁剪：汇总与查询都显式带上 occurred_at 半开区间；建议按日预建未来 30 天分区，避免写入落到 default 分区后再回搬。
- 并发：后台 writer 可改为按 org_id 哈希的 2 到 4 个 worker，每个 worker 独立事务与独立临时表，冲突目标不变，写入吞吐可随 worker 数提升。
- 传输：COPY 数据先压缩再落库，或在同机部署以消除隧道，在带宽受限时收益最直接。

### 调优 A/B 实测：单批条数对接收 P95 的影响

只压采集接口（`python -m bench.run --sizes <n> --api-batch 25 --api-only --label batch25`），同一台机器、同一并发 50，只把单批条数从 250 降到 25，用来验证上文「批量大小」这条判断：

| 数据量 | 单批条数 | 接口 P95 (ms) | 接口吞吐 (req/s) | 判定 |
| --- | --- | --- | --- | --- |
| 100,000 | 25 | 62.3 | 1411.6 | 达成 |
| 500,000 | 25 | 131.3 | 759.2 | 达成 |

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
  ->  Append
        ->  Seq Scan on events_p20261116 events_1
              Filter: ((deleted_at IS NULL) AND (occurred_at >= '2026-11-16 08:00:00+08'::timestamp with time zone) AND (occurred_at < '2026-11-17 08:00:00+08'::timestamp with time zone))
        ->  Seq Scan on events_p20261117 events_2
              Filter: ((deleted_at IS NULL) AND (occurred_at >= '2026-11-16 08:00:00+08'::timestamp with time zone) AND (occurred_at < '2026-11-17 08:00:00+08'::timestamp with time zone))
```

按联系人取最近 50 条（部分索引）：

```text
Limit
  ->  Sort
        Sort Key: events.occurred_at DESC
        ->  Append
              ->  Index Scan using events_p20261116_org_id_contact_id_occurred_at_idx on events_p20261116 events_1
                    Index Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid))
              ->  Bitmap Heap Scan on events_p20261117 events_2
                    Recheck Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid) AND (deleted_at IS NULL))
                    ->  Bitmap Index Scan on events_p20261117_org_id_contact_id_occurred_at_idx
                          Index Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid))
              ->  Bitmap Heap Scan on events_p20261118 events_3
                    Recheck Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid) AND (deleted_at IS NULL))
                    ->  Bitmap Index Scan on events_p20261118_org_id_contact_id_occurred_at_idx
                          Index Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid))
              ->  Bitmap Heap Scan on events_p20261119 events_4
                    Recheck Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid) AND (deleted_at IS NULL))
                    ->  Bitmap Index Scan on events_p20261119_org_id_contact_id_occurred_at_idx
                          Index Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid))
              ->  Index Scan using events_p20261120_org_id_contact_id_occurred_at_idx on events_p20261120 events_5
                    Index Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid))
              ->  Bitmap Heap Scan on events_p20261121 events_6
                    Recheck Cond: ((org_id = 'd4aef66f-48d5-5168-9e41-aba724031e9a'::uuid) AND (contact_id = '01b3bb71-48c4-5159-9a9f-afec3b4b659d'::uuid) AND (deleted_at IS NULL))
                    ->  Bitmap Index Scan on events_p20261121_org_id_contact_id_occurred_at_idx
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
| 100,000 | 100,000 | 100,000 | 是 | 8 | 57.1 |
| 500,000 | 500,000 | 500,000 | 是 | 8 | 281.6 |

证据文件：

- `docs/checks/bench-10000.log`：该数据量的完整阶段日志，含每一条指标行。
- `docs/checks/bench-100000.log`：该数据量的完整阶段日志，含每一条指标行。
- `docs/checks/bench-500000.log`：该数据量的完整阶段日志，含每一条指标行。
- `docs/checks/bench-negative.log`：负向与边界用例输出。
- `docs/checks/env.log`：环境探测输出。
- `docs/checks/metrics.json`：报告与日志共用的指标源。
- `docs/checks/bench-report.png`：本报告的截图；`docs/checks/bench-run-terminal.png`：复跑输出的终端截图。

## 已知缺口

- 数据库不在本机，链路往返被放大，绝对数字不能当作 4 核 8 GB 同机部署的预测值；相对比较与判定逻辑可以复用，验收需在目标机复跑同一条命令。
- 幂等键为 (org_id, event_id, occurred_at)，分区表无法建立跨分区的全局唯一约束；客户端重试保持 occurred_at 不变时幂等成立，若重试改写 occurred_at 会落到另一分区并重复入库。生产环境需要独立的全局去重表或写入侧幂等缓存。
- 异步管道只有一个 writer，除积压上限外没有额外流控；接收速率远高于写入速率时，积压会体现为内存增长与排空时间，而不是接口 5xx。
- 未测试数据库崩溃恢复、主备切换与长事务对 COPY 的影响；这些属于运维验收项。
- 同一套脚本在同一环境重复运行时，接口 P95 与 COPY 吞吐会有约 10% 到 30% 的波动（隧道与远端实例与其它使用者共享）；本报告只保留最后一次完整运行的数字，阈值附近的结论应按区间理解，而不是当点值。

