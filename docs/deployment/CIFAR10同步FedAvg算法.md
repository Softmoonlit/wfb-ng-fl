# CIFAR-10 同步 FedAvg 参考算法

五端作业使用 `wfb_ng.fl.cifar10_resnet18` 的完整三入口。服务端在 `server.json` 中配置 `client_entry`、`aggregate_entry` 和 `evaluate_entry`，对应值为 `wfb_ng.fl.cifar10_resnet18:client_entry`、`wfb_ng.fl.cifar10_resnet18:aggregate_entry` 和 `wfb_ng.fl.cifar10_resnet18:evaluate_entry`。服务端通过 `cifar10_data_dir` 指定本机数据目录，客户端通过 `--cifar10-data-dir` 指定。两个配置均要求绝对路径。

## 数据与训练

从官方 CIFAR-10 Python 归档解出 `data_batch_1` 至 `data_batch_5` 和 `test_batch`。读取器先核对代码中固化的官方 SHA-256，再解析文件。各端用相同 `algorithm_config.data_seed` 派生五份分层 IID 分区，每份包含 10,000 张训练图像，各类别 1,000 张。服务端使用全部 10,000 张测试图像。

各客户端每轮使用 CUDA 执行一个完整本地 epoch，批量大小为 64，SGD 学习率为 0.01，无动量和权重衰减。输入转换为 FP32 后除以 255。服务端在 CUDA 上评估，在 CPU 上聚合。浮点状态按样本数加权，BatchNorm 的整数计数器按元素取最大值。

## 逐轮证据

每份更新须通过节点、轮次、模型摘要、张量格式与样本数核验。服务端收齐五份后才聚合。更新元数据记录本地训练开始、结束和单调时钟耗时。汇总时使用客户端本机单调时钟计算的训练耗时。
