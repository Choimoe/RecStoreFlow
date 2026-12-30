# RecStore 原生后端与快照验证

[返回首页](../README.md)

原生模式使用独立的 RecStore 源码与构建目录。准备好与本机 PyTorch ABI 匹配的扩展后，先用下面的独立实验验证，再按[部署说明](../README.md#原生模式)启动所有微服务。

## 构建依赖

请在 RecStore 源码目录按对应修订的说明配置 CMake，编译 `ps_server` 和 `recstore_torch_ops`。需要 PS 内部指标时，配置 `-DUSE_PERF_REPORT=ON`，并编译 `report`。检查 Python、PyTorch 和本地扩展的 ABI 是否匹配。

构建时若遇到 `Enqueue` 参数数量错误，可核对 `src/base/report/report_client.cpp`。验证过的修订 `30f01783d` 中，`send_json_request` 漏传队列上限。当时的构建副本调用一次 `ResolveConfig()`，将 `config.remote_queue_max` 传给 `Enqueue`。已修复的修订可跳过此步骤。

## 独立训练与恢复

独立入口 `native_flow.py` 直接启动真实 RecStore 进程，不使用轻量后端或 JSON 权重。需要与 PyTorch ABI 匹配的 RecStore 构建、对应的 Python 源码、可用的 gRPC 和本地共享目录。无原生库时直接失败，不回退到模拟后端。

在项目根目录执行以下命令，将示例路径替换为本机的源码与构建目录。

```bash
source .venv/bin/activate
export RECSTORE_ROOT="/path/to/RecStore"
export RECSTORE_BUILD="$RECSTORE_ROOT/build"
python native_flow.py
```

也可用 `--source`、`--build` 指定路径，默认构建目录为源码下的 build。需要 bin/ps_server 和 lib/lib_recstore_ops.so。仅安装项目的 requirements.txt 不包含 PyTorch。

1. 复制并调整源码的 recstore_config.json，使用两个本地 gRPC 分片和独立 KV 目录。训练 64 用户、64 物品的 16 维 MF 模型，合成样本 2048 条，按 ID 模 4 是否相等生成标签。每批 pull、求导、update，由 PS 执行 SGD。
2. 第 192 步调用 save_sparse_checkpoint 保存分片及 manifest.json，记录全表摘要和全部用户物品对的预测。停止训练 PS 和客户端。
3. 检查模型定义、分片名称与大小。新 PS 用指定版本目录启动恢复，on_missing=fail。新客户端只注册表，不初始化权重。训练损失须下降，恢复前后参数摘要和 4096 个预测须完全一致。结束后关闭本次启动的进程。

每次创建独立的 data/native/mf-*/ 目录。完整运行的 report.json 包含快照绝对路径、分片大小、损失和误差。train/ 和 serve/ 分别保存配置、ps.log、worker.log 和 result.json。训练损失只用于验证参数更新，不代表泛化表现。

使用同一个终端单独恢复推理（将路径替换为输出的实际版本目录）：

```bash
python native_flow.py --restore /path/to/step-00000192 --user 0 --item 4
```

只需该版本的 manifest.json 和两个分片文件，不读取训练进程的预测记录。用户和物品 ID 范围均为 0–63。本模式执行一次批量推理并打印指定结果，不常驻。

## 手动切流

以下以版本 1 和 2 为例，实际编号请查 /versions。若版本还没创建，先对 /flows/backup/run 分别提交 {"epochs":1} 和 {"epochs":12}。

```bash
curl -s localhost:8712/versions
curl -s localhost:8710/flows/publish/run -H 'Content-Type: application/json' -d '{"version":1,"percent":100}'
curl -s localhost:8710/flows/publish/run -H 'Content-Type: application/json' -d '{"version":2,"percent":50}'
curl -s localhost:8710/inspect/instances
curl -s localhost:8713/predict -H 'Content-Type: application/json' -d '{"user":0,"item":4}'
curl -s localhost:8710/flows/evaluate/run -H 'Content-Type: application/json' -d '{}'
```

- 8712 的 GET /versions 和 /versions/{version} 查看不可变版本、训练步数、训练损失、S3 前缀和文件摘要。分片先传，manifest.json 最后传，逐文件回读校验成功后才登记 SQLite 版本。
- 8710 的 GET /inspect/instances 查看各版本的 PS、Worker PID、端口及参数摘要。每个版本独立启动两分片 PS 和一个常驻 Python Worker，通过本地套接字接收请求，实时 pull 用户与物品参数。上线前核对原训练参数摘要。
- 8713 的 POST /route 对已加载版本切流。percent 为 1–99 时按用户 ID 稳定分桶，100 时切换全量基线。用旧版本和 100 可回滚。未加载的版本先走 publish。GET /current、/routes、/metrics 可查路由与合成回放结果。在线 predict 不含标签，不计入回放 LogLoss。
- 切走流量后，对 8710 执行 DELETE /instances/{version} 释放闲置实例，不删除快照。仍在路由上的版本返回 409。重复演示前建议释放不用的版本，以免占用内存。

单机部署时，服务间共享运行目录，工作流传递任务和下载标识。接口没有鉴权，不要对公网开放。仅支持本项目的双分片 MF 格式。

## 轻量模式可选的外接 PS

- 默认使用内存参数和本地文件。接入 S3/MinIO 时预建独立桶，设置 FLOW_BUCKET、FLOW_S3_ENDPOINT 和标准 AWS 凭证环境变量。切换后端时使用单独的 FLOW_DATA。
- 接入 RecStore 时，在装好 PyTorch 和 RecStore 原生扩展的环境中启动独立测试 PS，设置 RECSTORE_CONFIG 为对应配置绝对路径，确保能导入 recstore.KVClient，再设置 FLOW_PS=recstore 启动。使用专用空实例，避免覆盖已有键。适配器使用 init_data、push 和 pull，表 recstoreflow_demo，槽 0 用于训练结果暂存，槽 1–1000 为版本，每槽 128 行、8 维 float32。
- 这个适配器使用 JSON 快照，仅导出参数表，不含优化器状态。训练在 NumPy 中完成，PS 负责保存结果和推理读取。真实 PS 与 S3 需要在对应环境另行联调。
