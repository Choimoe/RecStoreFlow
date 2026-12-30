# RecStoreFlow

RecStoreFlow 把推荐模型的训练、归档、发布和在线预测拆成可独立运行的服务。训练结束后，归档服务返回模型版本号。发布时，推理服务按版本恢复快照并完成一次试算，实验服务随后修改流量分配。训练进程退出后，已经上线的模型可以继续提供预测。

[快速启动](#快速启动) · [系统架构](#系统架构) · [部署方式](#部署方式) · [使用说明](#使用说明) · [模拟 K8s 调度](#模拟-k8s-调度) · [项目结构](#项目结构) · [运行测试](#运行测试)

## 快速启动

在 Linux 上准备 Python 3.11 或更高版本。以下命令使用 NumPy、SQLite 和本地文件，适合先体验工作流和管理后台，无需 GPU、RecStore、MinIO 或前端构建工具。

```bash
git clone https://github.com/Choimoe/RecStoreFlow.git
cd RecStoreFlow
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python start.py
```

等终端打印 `http://127.0.0.1:8710/`，打开[管理后台](http://127.0.0.1:8710/)或 [OpenAPI 文档](http://127.0.0.1:8710/docs)。在项目根目录另开终端运行演示。

```bash
.venv/bin/python demo.py
```

演示会新建两个模型版本，依次发布基线和 50% 候选版本，检查同一用户的分组与预测结果，回放样本，最后动态部署回滚流程并切回本次基线。终端打印 `PASS` 后，在[执行记录](http://127.0.0.1:8710/#runs)查看每一步的输出和耗时。演示会改动路由，请使用独立环境。按 Ctrl+C 停止启动器及子进程。

## 系统架构

控制服务负责服务注册与发现、应用管理、顺序工作流和后台页面。其余 9 类服务通过 HTTP 独立提供接口。下图展示原生模式的主要调用关系，箭头表示调用方向。

```mermaid
flowchart TB
    UI["管理后台 / API 客户端"] --> C["控制服务<br/>注册中心与工作流引擎"]
    C -->|训练| T["训练服务"]
    C -->|保存与下载| A["归档服务"]
    C -->|发布与预测| E["实验服务 · A/B 分桶"]
    C -->|恢复与检查| G["流量网关"]
    T --> F["配置中心"]
    T --> D["数据集服务"]
    D -->|导入| H[("HDFS")]
    D -->|数据快照| M[("MinIO / S3")]
    A -->|模型快照| M
    E -->|按版本打分| G
    G -->|选择同版本副本| I["推理服务 · A / B / C"]
    C -->|管理队列与实验| K["模拟 K8s 调度 · scheduler.db"]
    T -->|申请训练资源| K
    I -->|申请常驻副本资源| K
    T -->|临时会话| P["参数服务 · RecStore PS"]
    I -->|常驻会话| P
    S["各服务与 PS 采集器"] -.-> O["观测服务"]
    O --> Q[("SQLite / ClickHouse")]
```

训练和推理 Worker 通过 RecStore 客户端直接访问双分片 PS。原生工作流传递训练标识、下载标识和版本号，模型文件由归档服务读写。三个机房是同一主机上的逻辑分区，共用网关、注册库及文件目录。跨机房演练只能验证路由行为。

| 服务与源码 | 默认 HTTP 端口 | 职责与主要状态 |
| --- | --- | --- |
| [control](services/control/) | 8710 | 管理应用、实例和流程，`control.db` 保存注册信息、流程修订及执行轨迹 |
| [parameter](services/parameter/) | 8711 / 8721 / 8731 | 管理各机房的 PS 会话、分片进程和参数读写 |
| [archive](services/archive/) | 8712 | 保存和校验快照，原生版本目录为 `catalog.db`，轻量模式为 `archive.db` |
| [experiment](services/experiment/) | 8713 | 选择模型版本、回放样本，`experiment.db` 保存路由，`traffic.db` 保存预测与行为 |
| [observability](services/observability/) | 8714 | 批量接收指标，查询质量与时序数据，使用 `telemetry.db` 或 ClickHouse |
| [gateway](services/gateway/) | 8715 | 协调副本恢复和健康检查，`gateway.db` 保存流量策略和重试记录 |
| [training](services/training/) | 8716 | 解析训练参数，启动训练任务，在 `training.db` 记录状态及结果 |
| [inference](services/inference/) | 8717 / 8727 / 8737 | 恢复模型，维护各版本的常驻 Worker，提供批量打分 |
| [configuration](services/configuration/) | 8718 | 按 AppKey 保存、查询和回滚训练配置，使用 `configuration.db` |
| [dataset](services/dataset/) | 8719 | 预览、校验和冻结输入，`dataset.db` 记录数据版本与内容摘要 |

## 部署方式

所有命令均从项目根目录执行。服务默认只监听回环地址，管理和采集接口没有鉴权。远程开发时可通过 SSH 转发 8710，避免将服务端口直接暴露到公网。

| 模式 | 启动命令 | 默认目录 | 适用场景 |
| --- | --- | --- | --- |
| 轻量 | `python start.py` | `data/` | 8 维 SGD、内存参数、JSON 权重快照 |
| 原生 | `python start.py --native` | `data/platform/` | 真实 RecStore PS、PyTorch Worker、双分片 Checkpoint 和 MinIO |
| 原生及本地 ClickHouse | `python start.py --native --clickhouse` | 另用 `data/ch/store/` | 需要查询高频服务打点和长尾延迟 |

### 原生模式

先完成快速启动中的 Python 依赖安装，再准备与 PyTorch ABI 匹配的 RecStore 构建。启动前确认 `RECSTORE_ROOT` 下有 `recstore_config.json` 和 `src/python/pytorch/`，构建目录下有 `bin/ps_server` 和 `lib/lib_recstore_ops.so`。可选的 `lib/libreport.so` 提供 PS 内部阶段指标。

```bash
source .venv/bin/activate
export RECSTORE_ROOT=/path/to/RecStore
export RECSTORE_BUILD="$RECSTORE_ROOT/build"
python -c "import torch; print(torch.__version__)"
command -v minio
python start.py --native
```

- 本地方式需要 PATH 中有 MinIO 服务端可执行文件。启动器在 18710 启动 MinIO，生成本次凭证，使用 `recstoreflow` 桶和数据目录下的 `objects/`。
- 已有对象存储时，提前建桶，设置 `FLOW_S3_ENDPOINT`、`FLOW_BUCKET`、`AWS_ACCESS_KEY_ID` 和 `AWS_SECRET_ACCESS_KEY`。启动器会跳过本地 MinIO。
- 本地 ClickHouse 需要可执行文件 `data/ch/clickhouse`，使用[本地配置](deploy/clickhouse-local.xml)和端口 18123。已有实例时设置 `FLOW_CLICKHOUSE` 为 HTTP 地址，按需设置 `FLOW_CH_USER` 和 `FLOW_CH_PASSWORD`，省略 `--clickhouse`。默认指标后端为 SQLite。
- 从 HDFS 导入前，配置 `FLOW_HDFS_IMPORT` 并确认服务账号能运行 `hdfs dfs -ls`。详见[数据集与训练任务](docs/training.md)。

### 运行目录与重启

默认的启动和数据路径与重构前一致。启动时可用 `FLOW_DATA` 指定独立目录。重启时保留原目录、后端和桶，启动器会按最近的路由重新加载活动模型。数据库、对象存储和快照应一起备份。两个实例不要共用同一个运行目录。

需要在同一主机再开一套演示时，在两个终端都设置以下变量，再分别执行 `python start.py` 和 `python demo.py`。

```bash
export FLOW_DATA="$PWD/data/sandbox"
export FLOW_PORT_OFFSET=100
```

此时控制服务在 8810，其他微服务与本地 MinIO 的端口也增加 100。本地 ClickHouse 仍使用固定端口和目录，第二套环境可使用默认 SQLite。

## 使用说明

### 注册和维护服务

启动器对每个进程调用 `GET /health`，再向控制服务提交 `POST /register/{name}?port=端口`。控制服务核对实例身份并写入注册库。在[微服务管理](http://127.0.0.1:8710/#services)可以查看探活结果，按服务或实例上下线。

```bash
curl -fsS http://127.0.0.1:8710/services
curl -fsS http://127.0.0.1:8710/resolve/training
```

在测试环境下线训练服务后，第二个请求返回 503。进程仍在运行，重新上线即可恢复服务发现。直接访问固定端口的请求不经过注册中心。

### 训练、发布与回放

| 已部署流程 | 节点执行顺序 | 如何使用 |
| --- | --- | --- |
| `backup` | `training.train` → `archive.save` | 选择配置和数据版本，训练后返回模型版本号 |
| `publish` | `archive.load` → `inference.restore` → `inference.check` → `experiment.route` | 指定模型版本与比例，先建立 100% 基线，再发布候选版本 |
| `evaluate` | `experiment.replay` | 按当前路由回放合成样本，按模型汇总样本数和 LogLoss |

1. 在[数据集管理](http://127.0.0.1:8710/#datasets)导入 CSV、Parquet 或 HDFS 目录并预览。也可以直接使用内置合成样本。模型支持 64 个用户和 64 件物品，编号为 0 到 63。
2. 在[配置中心](http://127.0.0.1:8710/#configs)选择线下应用 `recflow.train`，设置训练轮数、批大小和学习率。在[训练任务](http://127.0.0.1:8710/#train)选择配置和数据集，运行两次并记下版本号。
3. 在[模型仓库](http://127.0.0.1:8710/#models)先将一个版本发布到 100%，再将另一个版本发布到 50%。比例表示按用户 ID 分桶的阈值。网关只会在已加载同一版本的健康副本间重试。
4. 在[在线实验](http://127.0.0.1:8710/#ab)重复预测同一用户，运行回放并检查分组。实际导入数据的模型效果应查看训练任务中的验证集指标。

```bash
curl -fsS http://127.0.0.1:8710/predict -H 'Content-Type: application/json' \
  -d '{"user":1,"item":4,"origin":"idc-b"}'
```

### 动态部署新流程

在[流程编排](http://127.0.0.1:8710/#flows)新建流程，拖入「下载快照」「恢复推理副本」「校验推理副本」，部署后选择版本运行。这个流程可以提前加载模型，保留原流量分配。也可以直接调用接口。

```bash
base=http://127.0.0.1:8710
curl -fsS -X PUT "$base/flows/preload" -H 'Content-Type: application/json' \
  -d '{"steps":["archive.load","inference.restore","inference.check"]}'
# 将 1 换成模型仓库中已存在的版本号
curl -fsS "$base/flows/preload/run" -H 'Content-Type: application/json' -d '{"version":1}'
curl -fsS "$base/runs"
```

同名部署追加修订，无需重启。运行时默认使用最新修订，也可用 `POST /flows/preload/run?revision=1` 指定旧修订。引擎依次执行 1 至 16 个白名单动作，将节点输出合并到后续输入。遇到错误时记录失败节点并停止，已经完成的操作不会自动撤销。需要回滚线上模型时，用 `publish` 将稳定版本重新发布到 100%。

### 查看运行情况

- [质量大盘](http://127.0.0.1:8710/#quality)按服务统计调用次数、失败率、平均耗时、TP99 与 TP999。
- [容灾观测](http://127.0.0.1:8710/#dr)按业务请求记录来源机房、实际承接机房和各次重试。选择隔离演练，可模拟机房不可用、延迟或报错。
- [线下监控](http://127.0.0.1:8710/#offline)查看训练曲线，[参数服务监控](http://127.0.0.1:8710/#ps)查看分片指标，[线上流量](http://127.0.0.1:8710/#traffic)查看真实分流和曝光点击。

## 模拟 K8s 调度

控制台的 **K8s 调度** 包含[实验管理](http://127.0.0.1:8710/#tasks)和[队列管理](http://127.0.0.1:8710/#queues)。先提交训练，等实验详情的输出中出现归档版本号，再发布推理。发布后可在“在线实验”发起预测。训练、发布和自定义流程共用同一套调度逻辑。

| 位置 | 训练队列 | 推理队列 |
| --- | --- | --- |
| 北京 · idc-a | `bj-recstore-training` | `bj-recstore-inference` |
| 上海 · idc-b | `sh-recstore-training` | `sh-recstore-inference` |
| 广州 · idc-c | `gz-recstore-training` | `gz-recstore-inference` |

每个队列默认交付 16 核 CPU、64 GiB 内存、4 张 A100。调度量是启动中、运行中、停止中的实验申请量之和。训练默认申请 4 核、8 GiB、1 张卡，推理每个副本默认申请 2 核、4 GiB、0 张卡。队列按提交顺序调度，三项资源都足够才会启动。申请超过交付量会立即报错。暂时没有空位时，训练最多等 55 秒，推理最多等 20 秒，超时后可恢复重试。

```bash
# 在上海训练，记下返回的 result.version
curl -fsS http://127.0.0.1:8710/flows/backup/run -H 'Content-Type: application/json' \
  -d '{"creator":"alice","training_queue":"sh-recstore-training","training_cpu":4,"training_memory":8,"training_gpu":1}'

# 将示例版本 1 换成上一步返回的版本号。此命令会将全部线上流量切到该版本
curl -fsS http://127.0.0.1:8710/flows/publish/run -H 'Content-Type: application/json' \
  -d '{"creator":"bob","version":1,"percent":100,"inference_queue":"bj-recstore-inference","inference_cpu":2,"inference_memory":4,"inference_gpu":0}'
```

- **实验管理**可按租户、队列和状态组合筛选。名称形如 `recstoreflow-training-mf-v3-20261230153000123456`。训练先使用临时编号，归档成功后换成正式版本号。实验 ID 始终不变。创建人是模拟身份，AppKey 继续用于区分业务和指标。
- **训练**在所选机房申请临时 PS 会话。停止后释放资源。恢复会按原参数与数据版本从头训练，完成后归档为新版本。目前只有训练完成时保存的 Checkpoint。克隆可更换队列、创建人和资源。
- **推理**默认在各启用机房加载副本，也可指定单个机房。同一机房重复发布同一版本复用已有副本。克隆时选择尚未部署该版本的机房或另一版本。克隆与恢复只加载模型，流量由发布流程控制。停止前需先将该版本移出基线和候选。系统重启会按原配置重新加载在线版本，历史实验可通过来源 ID 追溯。
- **资源监控**每 2 秒采样一次，保留最近 300 个点。原生模式统计 Worker 和 PS 的 CPU 核数与 RSS 合计，轻量模式展示共享进程数据。详情还可查看调度事件、输入输出和原生日志末尾。模拟配额只控制准入，不实施操作系统资源隔离，也不会分配物理显卡。

[调度模块](shared/scheduler.py)通过同一台机器上的 SQLite 事务检查并预留资源，[控制服务](services/control/k8s.py)提供管理接口。无需安装 Kubernetes。`GET /k8s/queues` 查询队列，`PUT /k8s/queues/{name}` 修改交付量（`cpu`、`memory`、`gpu`）。`GET /k8s/experiments` 支持 `tenant`、`queue`、`status`、`offset`。使用 `GET /k8s/experiments/{id}` 查看详情，向该路径追加 `/clone`、`/resume` 或 `/stop` 并发起 POST 执行操作。可在全新的独立环境运行 `python tests/check_k8s.py http://127.0.0.1:8710`，测试会调整配额、创建版本和切换流量。

## 项目结构

```text
services/          每个微服务一个目录，名称与注册名一致
  control/         api.py、registry.py、workflows.py、applications.py、observations.py
  training/        训练任务接口、NumPy 和 RecStore 两种训练实现
  parameter/       参数管理，local.py 与 native.py 分别提供两种后端
  archive/         快照归档与模型目录
  inference/       推理副本管理与打分
  experiment/      A/B 分流、回放和行为记录
  gateway/         副本探活、故障转移和路由日志
  configuration/   训练配置版本管理
  dataset/         数据集接口、来源读取与校验
  observability/   指标接收、聚合查询和存储
shared/            HTTP 调用、服务地址、SQLite、AppKey 查询和打点 SDK
recstore_runtime/  PS 进程、模型定义、训练与推理 Worker、原生指标采集
deploy/            服务启动顺序、后端选择和本地 ClickHouse 配置
web/               控制服务直接提供的前端静态文件
tests/             单元测试与部署后的集成检查
docs/              训练、部署与运维指南
```

启动入口是 [start.py](start.py)。[启动器](deploy/launcher.py)按服务选择 Uvicorn 模块，端口集中在 [shared/settings.py](shared/settings.py)。历史流程中的 `parameter.train`、`parameter.restore` 和 `parameter.check` 仍可使用。直接调用 Uvicorn 时，原来的 `control:app` 改为 `services.control.api:app`。

## 运行测试

```bash
python -m unittest discover -v
```

下列检查会创建数据、修改路由或注入演练故障。请使用独立部署，端口按实际环境调整。

```bash
# 先运行 demo.py 建立基线，再验证上下线与流程修订
python tests/check_control.py http://127.0.0.1:8710
python tests/check_datasets.py http://127.0.0.1:8710
python tests/check_training.py http://127.0.0.1:8710
python tests/check_observability.py http://127.0.0.1:8710 http://127.0.0.1:8714
# 先在模型仓库发布两个不同版本，候选比例设为 50%，确认三个机房均已加载
python tests/check_failover.py http://127.0.0.1:8710
```

[数据集与训练任务](docs/training.md) · [原生 PS 与 Checkpoint 验证](docs/recstore.md) · [指标接入与故障演练](docs/operations.md)
