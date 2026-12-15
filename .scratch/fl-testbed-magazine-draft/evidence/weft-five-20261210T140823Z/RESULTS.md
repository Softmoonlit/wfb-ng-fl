# 五端 CIFAR-10 同步 FedAvg 实测证据

本目录归档 2026-12-10 至 2026-12-11 在真实 Jetson 与 WFB 链路上完成的五客户端实验。固定拓扑为 fl00 服务端与 fl01–fl05 客户端，作业目标节点为 `[1, 2, 3, 4, 5]`。本批结果只适用于该五客户端集合，不外推八客户端、十客户端或平台容量。

## 结果边界

正式矩阵包含三组配置、两个交替区组，每次计划 8 轮：

| 配置 | 频宽 | 下行／上行 MCS | 下行注入速率 | 完整作业 | 完成轮次 | 完整作业末轮准确率 |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| high | 40 MHz | 4／5 | 18,000 kbps | 1／2 | 14／16 | 47.62% |
| low-mcs | 40 MHz | 3／4 | 18,000 kbps | 2／2 | 16／16 | 47.62%、47.62% |
| third | 20 MHz | 4／5 | 8,000 kbps | 1／2 | 8／16 | 47.62% |

六次正式尝试中，4 次完整完成，共完成 38／48 轮：

- `weft-five-formal-b2-third` 在第 1 轮因 fl05 的 `update_submit_failed` 失败，完成 0 轮；
- `weft-five-formal-b2-high` 完成前 6 轮，第 7 轮因 fl03 心跳失联而记录 `participant_offline`；该轮没有任何客户端更新通过验收；
- high 与 third 都只有一次完整 8 轮结果，不能据此计算两次完整重复的均值；
- 只有 low-mcs 具备两次完整 8 轮重复，Figure 5 的配对均值仅覆盖该组。

权威汇总为 [delivery-verification.json](formal/delivery-verification.json)、[attempts.csv](formal/attempts.csv) 和 [failed-rounds.json](formal/failed-rounds.json)。Figure 4、Figure 5 与逐轮输入分别见 [figure4.csv](formal/figure4.csv)、[figure5.csv](formal/figure5.csv) 和 [rounds.csv](formal/rounds.csv)。

## 冻结条件

- 训练实现来自提交 `0b4c5dd`，实验文档入口来自 `e8d9bb7`，20 MHz 注入速率边界来自 `b04c601`；
- 模型制品 SHA-256 为 `4b55cee2f0bdcfbbf610167a505efee0e2c50e3306fed02bda3613807c234e96`；
- 三组射频参数及六次等量通信预测试见 [freeze.json](freeze.json)；
- 准备、单方向 I/O 和整轮期限分别为 300、600 和 1,500 秒；
- 六台均核对 15 W nvpmodel 限制、实际射频状态、原生进程参数、FEC 读回与运行制品摘要；逐作业读回保存在各目录的 `boards.json`；
- CIFAR-10 原始数据不入库，其逐文件 SHA-256 保存在环境清单、作业终态和交付复核中。

五端纯通信预测试的六份 `progress.jsonl` 与 [matrix.log](matrix.log) 一并保留。单轮资格试验位于 [qualification](qualification/weft-five-qualification-b0-high)，正式作业位于 [formal](formal)。

## 前置检查与负面证据

管理身份与候选节点检查见 [SSH 与空口预检](../preflight-ssh-air-20261210T131837Z)，固定 fl00–fl05 后的服务、射频与 TUN 检查见 [五端预检](../preflight-five-20261210T132335Z)。预检结论需分开解释：

- 64 KiB TCP 双向校验 10／10 通过，大小和 SHA-256 一致；
- UDP 小包探针有 3／10 失败，原始结果保留，不能表述为所有预检报文均成功；
- fl06–fl10 的管理候选探测不属于本批固定参与集合；
- 区组二首次启动前因 fl02、fl04 可用空间不足而在提交作业前阻断，记录见 [preflight-blocked-b2-third](preflight-blocked-b2-third)；完成具名归档和校验后才恢复采集，过程见 [resume-after-storage-recovery.log](resume-after-storage-recovery.log)。

## 入库证据与本地原始证据

Git 中保留可审阅的小型证据：冻结配置、环境与发布摘要、预测试进度、逐作业准入与终态、逐轮计时、模型摘要链、无线及功率读回、逐端接收统计、失败记录和图表输入。

以下大体积或可重建内容不进入普通 Git 历史：

- 官方 CIFAR-10 数据字节、初始模型和安装包缓存；
- PID、smoke 临时载荷、发布 tar 与未完成 tar；
- 正式作业的原生 WFB 日志、端侧证据 tar 和高频状态流。

本地保留的原始日志和端侧证据包共 432,644,128 字节（约 412.6 MiB）。其相对路径、字节数和 SHA-256 记录在 [raw-evidence-manifest.json](raw-evidence-manifest.json)。当前采集机可据此做字节级核验；普通 Git 克隆只包含派生结果，不能在缺少这些外部原始制品时重新运行完整的 `verify-delivery.py`。`job-receivers.json` 另记录了实际解析的端侧 `role_service.log` 摘要，便于把接收统计追溯到原始内容。

## 可重复生成范围

[summarize-training.py](summarize-training.py) 只读取六个正式作业的 `job.json`、`rounds.json` 和 `terminal.json`，可重新生成 `attempts.csv`、`rounds.csv`、`failed-rounds.json`、`figure4.csv` 与 `figure5.csv`。完整客户端模型链和逐端接收统计的字节级重验依赖上述本地原始证据，不应把派生 JSON 等同于原始归档。
