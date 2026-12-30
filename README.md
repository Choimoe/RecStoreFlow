# RecStoreFlow

## 第六阶段 · 独立训练和推理服务

运行 `source .venv/bin/activate` 和 `python start.py --native --clickhouse`。打开[管理后台](http://127.0.0.1:8710/)。原有的 parameter.train、parameter.restore、parameter.check 工作流节点仍可执行，前端按新服务名称展示。新流程建议使用 training.train、inference.restore 和 inference.check。

| 角色 | HTTP 端口 | 职责 |
| --- | --- | --- |
| training | 8716 | 解析任务输入，申请临时 PS，启动训练 Worker，记录训练结果并释放 PS |
| inference | 8717 / 8727 / 8737 | 每机房持有各版本的推理 Worker，加载、校验、预测和卸载 |
| parameter | 8711 / 8721 / 8731 | 启停本机房的双分片 PS，提供会话清单与原生 gRPC 参数访问 |
| configuration | 8718 | 按线下 AppKey 保存训练参数修订，支持历史回滚 |
| dataset | 8719 | 导入、校验和读取不可变数据集快照 |

训练服务、推理服务和 PS 各自运行在独立进程中，服务间以 HTTP 传递会话和任务 ID。训练和推理 Worker 读取本机共享的配置文件后直接通过 RecStore 客户端访问 PS。每个推理进程仅使用同环境、同机房的 PS。网关探测推理实例与 PS 会话。停止训练服务不会触发在线服务退出。数据目录、进程号和文件路径仍按单机设计，多主机部署需要替换共享路径和会话回收机制。

### 从数据到模型

1. 在[数据集管理](http://127.0.0.1:8710/#datasets)选择「导入数据」。可直接点击「填入示例」，也可导入 CSV 或 Parquet。用户、物品 ID 范围都是 0–63，每个组合仅允许出现一次，标签为 0 或 1。可选 split 列接受 train 和 validation。省略该列时将末尾 floor(N/5) 条留作验证，至少一条。两组都必须非空。
2. 在[配置中心](http://127.0.0.1:8710/#configs)选择线下应用，发布训练配置。同名且同 AppKey 的每次保存都增加修订号。回滚会把选定内容发布成新修订，已有任务和工作流的固定版本不会随之改变。
3. 在[训练任务](http://127.0.0.1:8710/#train)新建训练，选择配置版本和数据集版本，可以再调整单次任务参数。使用导入数据时读取全部训练行，samples 只控制内置合成数据。任务程序按实际行数计算训练步数。验证数据只有一类标签时 AUC 为空。
4. 勾选两个已完成任务比较曲线、验证指标、参数、吞吐、步耗时和 Checkpoint 耗时。性能数据为原生 Worker 各次打点的算术平均值，旧任务缺少的项显示为横线。复用任务可带回原配置和数据集。模型详情中的 training.lineage 保存了参数、配置版本、数据摘要以及训练代码摘要。代码摘要覆盖 training.py、native_worker.py 和 native_schema.py，不包含 RecStore 二进制。
5. 从模型仓库发布，网关并行恢复同一版本的三套推理 Worker。现有实验回放仍使用合成标签，导入数据的效果请看对应训练任务的验证指标。

```csv
user,item,label,split
0,1,1,train
1,3,0,train
2,4,1,validation
3,4,0,validation
```

### HDFS、Parquet 与导入前预览

安装 requirements.txt 中的 PyArrow。数据集服务使用 PATH 中的 `hdfs` 命令和当前账号的 Hadoop 配置，需要具备列目录和读取文件的权限。下面的集群名和目录仅为示例，请替换成实际授权的导入根目录，再启动服务。

```bash
source .venv/bin/activate
export FLOW_HDFS_IMPORT=hdfs://cluster/user/rec/ctr
python start.py --native --clickhouse
```

在「数据集管理 → 导入数据」选择「HDFS 文件或目录」。同一目录可以填 `hdfs://cluster/user/rec/ctr/dt=20261230/`、`/user/rec/ctr/dt=20261230` 或 `dt=20261230`。也可以直接指定单个文件。完整 URI 的集群和端口须与根目录相同，不能使用通配符或跳出根目录。若根目录只写绝对路径，客户端使用 Hadoop 默认文件系统，页面请填绝对或相对路径。未配置根目录时禁用 HDFS 导入，其他来源仍可用。

- HDFS 递归读取目录，忽略以点或下划线开头的子目录和文件，只选 .csv 或 .parquet。两种格式并存时须指定一种。按完整路径排序后依次读取，各分片的训练列和类型须一致，跨文件检查重复，合并后只划分一次验证集。
- 本地可上传单个 CSV 或 Parquet。MinIO / S3 选择当前桶 imports/ 下的相对文件路径。Parquet 按列名读取整数 user、item 和数值或布尔 label，可选字符串 split，其他列忽略。CSV 须按示例表头排列。
- 点击「预览数据」查看文件数、训练字段类型、两组总行数及各组前 6 条。预览会完整校验，不生成版本。提交时重新读取，若训练数据摘要变化会要求重新预览。数据集版本详情保存来源路径、格式和列类型。
- 当前模型最多容纳 64 × 64 个不同用户物品对。单个 CSV 上限 512 KiB，单个 Parquet 上限 8 MiB，解压后上限 32 MiB。一次 HDFS 导入最多 32 个匹配文件，合计 8 MiB。扫描和读取总预算约 180 秒。适合小规模快照，训练阶段不直接扫描 HDFS。
- 原生模式把校验后的分组写入 MinIO 的 datasets/，轻量模式未配置对象存储时保存在本地。每次训练读取指定版本的快照并校验 SHA-256，不依赖源文件继续存在。

```bash
curl -sS http://127.0.0.1:8710/manage/preview -H 'Content-Type: application/json' \
  -d '{"source":"hdfs","path":"dt=20261230/","format":"parquet"}'
```

导入时向 `POST /manage/datasets` 提交相同参数，并增加 `name` 和可选的 `preview_digest`（预览返回的 digest）。本地 Parquet 上传使用 `source=parquet`，content 为文件的 Base64 编码。

在隔离部署执行 `python check_datasets.py http://127.0.0.1:8810` 检查预览、导入及快照。追加一个完整 HDFS 目录 URI 可测试训练归档。该目录应包含按路径排序的两个 Parquet 文件，user 均为 1，item 分别为 0–19、20–39，label 为 item 对 2 取余，不带 split。测试会创建数据版本和模型。

### 工作流接口

管理端口 8710 提供 GET /inspect/configs、/inspect/datasets、/inspect/jobs，以及 POST /manage/configs、/manage/rollback、/manage/datasets 和 /manage/read。配置和数据版本均以响应的 id 引用，revision 是同名实体中的序号。以下请求在已启动的环境创建配置和数据集，然后发起真实训练与归档。

```python
import requests

root = "http://127.0.0.1:8710"
def post(path, **payload):
    result = requests.post(root + path, json=payload, timeout=270)
    result.raise_for_status()
    return result.json()

config = post("/manage/configs", name="mf-small", appkey="recflow.train",
              params={"epochs": 2, "learning_rate": 0.05})
dataset = post("/manage/datasets", name="clicks", source="csv",
               content="user,item,label\n0,0,1\n1,0,0\n2,2,1\n3,1,0\n")
result = post("/flows/backup/run", config_id=config["id"], dataset_id=dataset["id"])
print(result["result"]["version"])
```

新工作流的 params 支持 config_id 和 dataset_id。参数优先级为运行时参数、工作流参数、配置修订、系统默认值。自定义应用通过 X-AppKey 指定，必须与所选配置一致。训练的客户端和训练指标归入 training，推理客户端指标归入 inference，服务端和进程资源归入 parameter。旧指标保留原来的服务名称。

隔离环境验收命令为 `python check_training.py http://127.0.0.1:8710`。它会创建两个数据版本、发布与回滚配置、训练两个模型并切换线上路由，只能用于可丢弃的测试环境。

## 第五阶段 · 多机房流量治理

启动命令仍为 `python start.py --native --clickhouse`。除了管理服务和存储组件，启动器会启动网关 8715，以及 IDC-A、IDC-B、IDC-C 的参数服务 8711、8721、8731。端口只监听本机。原生模式下每个已发布模型在每个机房各有一个 worker 和一套独立双分片 PS，共用一份已下载、校验的 Checkpoint。两版本需要六套推理进程。普通演示模式也有三个服务进程。旧版 FLOW_PS=recstore 外接单 PS 的演示模式仅使用一个机房。

### 演练步骤

1. 发布至少一个模型。打开[容灾观测](http://127.0.0.1:8710/#dr)，选择线上应用和「隔离演练」。点击「生成演练流量」，浏览器最多串行发送 300 个请求，切换页面会停止发送。
2. 来源选「按权重生成来源」可观察整体分布。指定 IDC-B 可以更快验证切换。点击「注入故障」，选择机房或实例，再选择不可用、随机失败或附加延迟。
3. 选择「从现在统计」查看新窗口。已知不可用的实例会被直接跳过，随机错误和超时会产生失败尝试。一次请求即使重试多次也只在矩阵中计入一次。成功承接占比的分母是全部成功请求，矩阵中每行的分母是该来源的全部请求。TP99 包括同一次请求在网关内的重试等待。
4. 点击「逐步恢复」或等待故障到期，观察 20 秒渐进回切。「全部恢复」立即取消当前 AppKey 的故障与演练回切限制。停止发流不会提前清除故障。演练规则只存在于网关内存中，重启即清除。
5. [流量路由](http://127.0.0.1:8710/#routing) 可按 AppKey 在线调整权重。演练和在线各保存一份策略，演示预测使用在线策略。权重总和必须为 100，零权重禁止路由至该机房。管理后台摘除实例会影响所有真实调用，不属于隔离演练。

### 调用和统计

- 通过管理端口 8710 访问 GET /dr/report、POST /dr/policy、POST /dr/fault、POST /dr/request。请求头 X-AppKey 默认 recflow.inference。网关的 [OpenAPI](http://127.0.0.1:8715/docs) 给出参数。来源筛选为 drill、live 或 demo，支持 seconds、since（Unix 秒）和 version。
- 在线调用先由实验服务稳定分桶，随后网关只在已加载该版本的健康实例间选择。请求可指定 origin。未指定时默认按 60/30/10 随机生成来源，优先本地，失败后按剩余权重跨机房。机房内随机均衡，单次请求最多尝试三个实例。每两秒探活，真实请求失败会短暂避开该实例的对应版本。没有候选时返回 503，不切换 A/B 版本。
- 发布时网关向启用的同环境副本并行恢复与校验。存在可用副本即可继续发布，实际成功列表保存在执行记录中。服务进程退出后需人工重启、重新登记并恢复模型，探活通过且版本已加载才会承接流量。单机逻辑机房共用主机、网关、注册中心和存储，无法抵抗整机故障。
- 隔离演练使用真实推理计算，不写线上行为表或请求质量统计。原生 PS 性能和资源指标仍会反映这部分负载。网关的服务打点以 drill、live、demo 区分，按来源机房归类。路由明细放在 FLOW_DATA/gateway.db，每 500 条清理到最近 24 小时且最多 25 万条，事件保留最近 5000 条。网关指标同时通过统一观测服务上报。
- 独立测试环境有两个活动版本时运行 `python check_failover.py http://127.0.0.1:8710`。脚本会创建测试应用、发送预测和故障演练请求，请与正式环境隔离。

指定来源的预测示例：

```bash
curl localhost:8710/predict -H 'Content-Type: application/json' \
  -d '{"user":1,"item":4,"origin":"idc-b"}'
```

## 应用管理与统一可观测性

本机已在 data/ch/clickhouse 准备独立的 ClickHouse 25.8.3.66 二进制。启动原生 PS、MinIO、ClickHouse 和管理后台：

```bash
source .venv/bin/activate
python start.py --native --clickhouse
```

本地 ClickHouse 配置见 clickhouse-local.xml，HTTP 监听 127.0.0.1:18123，数据在 data/ch/store。新机器可将官方 clickhouse-common-static 包中的 usr/bin/clickhouse 复制到 data/ch/clickhouse 并赋予执行权限。也可以设置 FLOW_CLICKHOUSE 为已有 ClickHouse 的 HTTP 地址，按需设置 FLOW_CH_USER、FLOW_CH_PASSWORD，启动时省略 --clickhouse。接收端需要创建、写入和查询 recflow_samples 表的权限。Grafana 可连接同一个 ClickHouse 查询此表，旧版专用表的面板 SQL 需要适配。省略 --clickhouse 且未设置 FLOW_CLICKHOUSE 时使用 FLOW_DATA 下的 telemetry.db。切换后端不会搬迁数据。

- [应用管理](http://127.0.0.1:8710/#applications) 中创建应用、修改名称、绑定外部上报来源。AppKey 固定对应线上或线下分组。训练和回放默认 recflow.train，发布和推理默认 recflow.inference。执行工作流或单次预测时可选择应用，API 调用可传 X-AppKey。流程执行记录保留本次选择。AppKey 只标记业务来源，模型、路由和权限没有租户隔离。
- [质量大盘](http://127.0.0.1:8710/#quality) 统计服务端业务写请求，包含工作流入口、下游调用和 HTTP 4xx/5xx。一次端到端请求可能产生多次服务调用。GET、探活、注册、配置修改、指标上报及未到达服务端的连接失败不计入。平均耗时和 TP99、TP999 基于筛选后原始耗时，单位 ms。分位数采用排序后下标 floor(N × p)。样本少于 1000 时 TP999 通常就是最大值。QPS 卡片按整个窗口平均，曲线按时间桶计算，只展示有数据的桶。
- [线下服务打点](http://127.0.0.1:8710/#custom) 和 [线上服务打点](http://127.0.0.1:8710/#onlineMetrics) 按 AppKey、服务、环境、机房、实例、任务或版本筛选，10 秒刷新。训练和 PS 详情仍可查本机历史记录。统一存储从启用时开始接收新样本，保留 7 天。平台内置 PS 读取现有 JSONL 后批量转发，不需要同时开启 remote。训练的 job 是训练 ID，推理的 job 是 V 加版本号。PS 原生数据按进程所属应用归类，共享推理 PS 的内部样本不能按每次请求的 AppKey 拆分。
- [微服务管理](http://127.0.0.1:8710/#services) 查看实例、健康状态和上报丢弃数。新增本机实例时设置独立的 FLOW_INSTANCE、FLOW_IDC、FLOW_ENV，使用相同 FLOW_DATA 和独立端口，启动后登记该端口。例：POST /register/experiment?port=8723。注册读取 /health 的实例身份。解析优先使用启用的默认地址，手动摘除后改用下一个启用的实例。推理网关独立探测同环境下的各机房副本并在故障时切流。观测 SDK 直接发送到 FLOW_OBSERVABILITY，默认 http://127.0.0.1:8714，不经过业务服务发现。

### 接入外部 RecStore 与自定义指标

启用 USE_PERF_REPORT，配置 observability.sinks 包含 remote，observability.remote.endpoint 指向 http://127.0.0.1:8714/report/来源ID。先在应用管理绑定来源 ID 与 AppKey、服务、实例、机房、环境。未带来源 ID 的 /report 默认归入 recflow.train 和 parameter。接收端兼容原生六字段，时间戳使用 Unix 微秒。

```bash
curl -f http://127.0.0.1:8714/report -H 'Content-Type: application/json' \
  -d "{\"table_name\":\"server_latency\",\"unique_id\":\"Get\",\"metric_name\":\"latency_us\",\"metric_value\":12.5,\"timestamp_us\":$(date +%s%6N),\"source\":\"ps\"}"
```

Python 业务进程可直接使用 telemetry.py。指标首次写入后自动出现在对应监控分组。Counter 按桶累加增量，Gauge 按桶取均值，Histogram 展示均值与长尾分位数。

```python
from telemetry import Metrics, flush

metrics = Metrics("recflow.train", "trainer", instance="trainer-02", idc="idc-b", job="bench-1")
metrics.counter("train.samples", 1024)
metrics.gauge("train.loss", 0.023)
metrics.histogram("train.batch_ms", 12.3, unit="ms")
flush()  # 短脚本结束前等待发送
```

HTTP 也可 POST /v1/metrics 或 /v1/metrics/batch，后者接受 1 至 2000 个对象的数组。必填 appkey、service、name、value，可选 kind、unit、instance、env、idc、job、stamp。查询 /v1/metrics/catalog、/v1/metrics/query、/v1/quality、/v1/dimensions 和 /healthz，详见 [8714 接口文档](http://127.0.0.1:8714/docs)。控制台通过 8710 的 /observe/ 代理读取。

上报使用有界内存队列，accepted 表示已接收。写入失败、队列满、进程异常退出时可能丢点，没有持久重试。/healthz 的 accepted、written、failed、rejected 为本次进程累计，SDK 丢弃量另见业务实例 /health。管理和采集端口只供可信本机使用，未提供公网鉴权。

验收时在独立数据目录启动测试环境后执行以下命令。检查脚本会创建测试应用和来源、写入模拟样本并触发一次预期的 422，请勿对正式指标库运行。

```bash
python check_observability.py http://127.0.0.1:8710 http://127.0.0.1:8714
```

## 训练配置和 RecStore 可观测性

本机执行 `source .venv/bin/activate`、`python start.py --native`。未显式指定 RECSTORE_ROOT 时，启动器优先使用本机 data/perf 中的独立构建。仅用作外部日志查看器时，也可使用 `FLOW_DATA=data/platform python -m uvicorn control:app --host 127.0.0.1 --port 8710`，只使用线下和 PS 指标页，不依赖 PS、MinIO 或 GPU；此时其他业务服务不可用。不要对同一目录同时启动两个控制服务。

- [线下训练大盘](http://127.0.0.1:8710/#offline)：新建训练、选择历史任务、查看训练/验证 LogLoss、验证 AUC、准确率、步耗时、梯度范数、去重率、吞吐和 Checkpoint 耗时。选择下拉框切换指标。可复用内置任务的参数或导出观测 JSON。
- [线上流量大盘](http://127.0.0.1:8710/#traffic)：按路由看预测请求、实测分流、转化与延迟，不混入训练、初始化和回放。
- [参数服务指标](http://127.0.0.1:8710/#ps)：选择训练任务、在线实例或外部日志，搜索指标，点击指标名看均值、最大值、样本数随时间变化。线上分组优先展示在线实例，线下分组优先展示最近训练。PS 端按分片调用计数，包含初始化、检查和评估，不可直接当成业务请求数。CPU 按单核 100% 计，RSS 是整个 PS 进程常驻内存，不是单表参数量。多个分片在同一进程时资源不按分片拆分。

### 可复现训练

训练对话框与流程节点共享以下参数。下例直接调用已部署的 backup 流程，返回训练 ID 和模型版本：

```bash
curl -s localhost:8710/flows/backup/run -H 'Content-Type: application/json' -d '{
  "epochs":8,"batch_size":32,"optimizer":"AdamW","learning_rate":0.015,
  "embedding_dim":32,"init_std":0.2,"seed":101,"samples":2048,
  "clip_norm":2,"ps_threads":4,"log_interval":4
}'
```

内置任务为 CPU MF 和合成数据，64 用户 × 64 物品。随机种子控制初始化、数据划分和批次打乱；从 4096 个唯一组合中留出 512 个验证组合，其余选取 samples 个训练组合。比较模型时固定 seed。支持 SGD、AdamW、RowWiseAdagrad；embedding_dim 可选 8、16、32、64、128。使用每批 BCE 总和求导，clip_norm=0 不裁剪，梯度范数在裁剪前记录。ps_threads 是 KV 配置的 num_threads，不代表实际进程线程数。每 log_interval 步及每轮结束记录一次区间统计；吞吐不含验证和存档，稀疏提交子项来自 RecStoreClient.consume_perf_stats。单次最多 10000 步，原生训练 Worker 超时 180 秒。配置写入原生 Manifest 的 extra.training，旧快照仍按原 16 维 SGD 设置恢复。

### 接入独立训练任务或 PS

不必将业务模型移入本项目。外部 RecStore 使用支持 `-DUSE_PERF_REPORT=ON` 的构建，分别在 PS 和训练进程启动前配置以下环境变量。路径应分开，每个独立进程建议单独一个日志。下例仅启用本地 JSONL；如果原系统还有其他上报目标，不要直接覆盖其配置。

```bash
export RECSTORE_REPORT_SINKS=jsonl
export RECSTORE_REPORT_JSONL_PATH=/path/to/client.jsonl
export RECSTORE_REPORT_LIBRARY=/path/to/build/lib/libreport.so
export RECSTORE_REPORT_FLUSH_EVERY_N=1
```

日志生成后，在能读取文件的机器运行（可经只读共享目录）：

```bash
python observe.py --name ranker-run-01 --root data/platform \
  --client /path/to/client.jsonl --ps /path/to/ps.jsonl \
  --training /path/to/training.jsonl --follow
```

三种输入可任选至少一种，去掉 --follow 一次性导入历史日志。--root 必须与控制服务 FLOW_DATA 一致。跟随模式每 250 ms 读取追加内容，Ctrl+C 停止，不修改外部文件；每次运行创建独立观测记录，从头读取，不续接旧记录。

- --client 和 --ps 使用 RecStore 原生字段 table_name、unique_id、metric_name、metric_value、timestamp_us。按来源、表、阶段、指标聚合，去掉 unique_id 中的请求时间戳；火焰图事件取末尾阶段名。每次接入最多 1024 条不同指标序列，解析失败或超限的样本计入 rejected。
- --training 使用每行一条 JSON，至少有非负整数 step 和一个数值指标。例如 `{"step":100,"epoch":1,"loss":0.42,"val_loss":0.48,"auc":0.79,"accuracy":0.73,"throughput":8560,"gpu_util_pct":86}`。未提供 epoch 时用 step；自定义数值指标可在训练步骤下拉框中选择。没有真实标签时不必填 AUC 或准确率。
- 指标接口：GET /observations 列出任务，GET /observations/{id}?seconds=300 查看时间窗口，seconds=0 查看保留的完整记录。指标点格式为 [Unix 毫秒时间、样本加权平均值、样本数、最大值]，图表最多约 100 个时间桶。训练点最多返回文件末尾 8 MiB 内的最近 10000 条；训练历史表只展示最近 100 行。

平台托管的 PS / Client 文件在采集追平且超过 8 MiB 时截短，SQLite 聚合仍保留；常驻推理的聚合保留约 24 小时。外部导入和已结束任务按目录持久保存，需自行管理磁盘。详细上报有 I/O 和 CPU 成本，本机诊断使用逐条 flush，不能把此模式的吞吐直接视作无打点性能。设置 FLOW_REPORT=0 可关闭托管进程原生上报；无数据时页面显示空值，不用模拟值替代。

### 原生构建说明

本机 RecStore 源码快照为 main-2 的 30f01783d，独立构建在 data/perf/build，未修改原仓库。构建产物和日志均在 git 忽略的 data/ 中。迁移时按 RecStore 对应环境配置 CMake，增加 -DUSE_PERF_REPORT=ON，构建 report、ps_server、recstore_torch_ops，保持 Python / PyTorch ABI 一致。该快照的 src/base/report/report_client.cpp 中 send_json_request 调用 Enqueue 漏传队列上限，本机在构建副本中改成读取一次 ResolveConfig() 并传入 config.remote_queue_max。其他修订若已修复无需改动。

## 流量大盘与行为打点

启动后打开 http://127.0.0.1:8710/#traffic 。先发布基线与候选版本，再选择「近 1 分钟」和「生成演示流量」。页面每 2 秒刷新，按路由展示版本目标比例、实际请求占比及转化，点击请求 ID 查看明细。生成器在当前浏览器串行发请求，每批最多 300 次、每秒最多 10 次，切换页面或手动停止后不再发新请求。它不是压测工具。

- 在线：实验服务收到并通过输入校验的 `POST /predict`。包含路由失败、下游调用失败，不含在网关被拦截的请求。延迟从实验服务进入推理逻辑算到获得结果，含服务发现和 PS 调用，不含写打点或浏览器网络开销。
- 演示：`POST /sample` 会真实调用当前推理后端，但成功后自动生成一次曝光，以用户和物品 ID 对 4 的余数是否相等模拟点击。请选「在线请求」排除演示数据。离线 replay、健康检查和模型加载不进入大盘。
- 行为：`POST /predict` 返回 request_id。业务方实际展示后向 `POST /events` 提交 {"request_id":"返回的 ID","event":"exposure"}，点击后以相同 ID 上报 click。重复事件返回 recorded=false，点击早于曝光返回 409。仅预测不计曝光。CTR 按唯一请求计算，没有曝光时不显示数值。
- 统计：`GET /traffic?seconds=300&source=live` 支持 60、300、900、3600 秒和 all、live、demo。按预测完成时间归属，包括后续回传行为；平均 QPS 为窗口请求总数除以窗口秒数，分位数只统计成功请求。SQLite traffic.db 保存演示用户和物品 ID，每次新请求写入时清理超过 24 小时的记录。仅供本地教学，勿直接用于收集真实个人数据。

## 第三阶段：可视化控制台

按下节准备原生依赖，执行 `python start.py --native`，等终端出现 http://127.0.0.1:8710/ 后在浏览器打开该地址。前端由控制服务直接提供，不依赖 Node.js、CDN 或单独的前端进程。远程开发时只需转发 8710 到本机，勿将无鉴权的管理接口暴露到公网。仅预览时可用 `python start.py`，这不会启动真实 PS 和 MinIO。

### 课堂演示

1. **微服务管理**：查看三个业务服务的注册地址、健康状态、服务发现开关。下线会阻止后续工作流发现该服务，并不杀死服务进程。
2. **训练任务**：新建训练，分别填写 1 和 12 个 Epoch，得到两个版本。原生训练结束后可查看每轮 Loss。执行记录展示各节点实际耗时、输出和错误，详情在运行期间自动刷新。
3. **模型仓库**：将第一个版本发布到 100%，第二个发布到 50%。核对两个实例的独立 PS、Worker 和端口。历史版本可再次发布到 100% 实现回滚。只有无流量的实例可释放。
4. **在线实验**：对同一用户重复预测，核对分桶；运行回放，对比两组 LogLoss。回放用合成标签，不代表实际点击效果。
5. **流程编排**：新建“灰度评估”，依次拖入下载快照、恢复参数、健康检查、流量分配、回放评估。选择不同于基线的候选版本，流量设为 20%，部署并运行。将比例改成 50% 后再次部署，在修订下拉框中选择 r1 或 r2 分别执行，无须重启。
6. **条件决策**：在已有双版本分流时，可另建流程选择“评估并择优上线”节点。它会重新回放并将全量流量切到 LogLoss 更低的版本，持平保留基线。两组必须都有样本。若只想看结果不切流，选择“回放评估”。
7. **故障演示**：下线实验服务，执行回放评估，查看失败节点，恢复服务后重试。

画布支持拖动排序、点击追加、上下移动、移除、另存为。流程为顺序执行，条件决策封装在服务节点内，不支持任意 DAG 或并行网关。参数为流程级默认值，运行时可覆盖。同名部署生成不可变修订，未部署的草稿只保留在当前页面。运行接口支持 `POST /flows/{name}/run?revision=1`，省略 revision 使用最新修订。失败不自动撤销已完成的操作。控制台按钮调用 backup、publish、evaluate 的最新修订，试验新组合时建议“另存为”。

## 第二阶段：MinIO 归档、版本发布与多实例 A/B 推理

启动前确认有第一阶段的 RecStore 构建和 PyTorch 环境，并在虚拟环境中安装 requirements.txt。需要 Linux、Python 3.11+。本机虚拟环境已安装 MinIO 服务端；重建环境时可安装 conda-forge 的 minio-server 并将 minio 加入 PATH，或使用外部 MinIO。

```bash
source .venv/bin/activate
export RECSTORE_ROOT="$(realpath ../RecStore)"
export RECSTORE_BUILD="$PWD/data/perf/build"
python start.py --native
```

等待终端打印 http://127.0.0.1:8710/docs 再操作。另一个终端执行 `.venv/bin/python demo.py`，会新建两个版本，依次全量上线、分流、回放和回滚。脚本结束时已回到本次基线，候选实例仍保留。Ctrl+C 停止启动器及其子进程。

默认启动仅监听 127.0.0.1:18710 的真实 MinIO，随机生成本次运行凭证。桶 recstoreflow 保存在 data/platform/objects，SQLite 元数据和任务日志在 data/platform 下。再次启动时，按最近的路由从 MinIO 下载并恢复活跃版本，不需要原训练进程。不要单独删除 SQLite 或对象目录。用 FLOW_DATA 指定独立目录可从空环境演示。

使用外部 MinIO 时设置 FLOW_S3_ENDPOINT、FLOW_BUCKET、AWS_ACCESS_KEY_ID、AWS_SECRET_ACCESS_KEY，提前建好桶，凭证需有此桶的读写权限。不要给已有数据目录切换桶。原生模式不会回退到本地 JSON 权重。

### 手动切流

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
- 8713 的 POST /route 对已加载版本切流。percent 为 1–99 时按用户 ID 稳定分桶，100 时切换全量基线。用旧版本和 100 可回滚；未加载的版本先走 publish。GET /current、/routes、/metrics 可查路由与合成回放结果。在线 predict 不含标签，不计入回放 LogLoss。
- 切走流量后，对 8710 执行 DELETE /instances/{version} 释放闲置实例，不删除快照。仍在路由上的版本返回 409。重复演示前建议释放不用的版本，以免占用内存。

本地单机教学环境：服务间共享运行目录传递任务和下载标识，工作流只传元数据。接口没有鉴权，不要对公网开放。仅支持本项目的双分片 MF 格式。

## 原生 PS：训练、保存、恢复与推理

独立入口 `native_flow.py` 直接启动真实 RecStore 进程，不使用下方 HTTP 原型或 JSON 权重。需要与 PyTorch ABI 匹配的 RecStore 构建、对应的 Python 源码、可用的 gRPC 和本地共享目录。无原生库时直接失败，不回退到模拟后端。

在项目目录中执行（以下为本机验证路径；临时构建被清理后需改用自己的构建目录）：

```bash
source .venv/bin/activate
export RECSTORE_ROOT="$(realpath ../RecStore)"
export RECSTORE_BUILD="$PWD/data/perf/build"
python native_flow.py
```

也可用 `--source`、`--build` 指定路径，默认构建目录为源码下的 build。需要 bin/ps_server 和 lib/lib_recstore_ops.so。现有虚拟环境可访问系统 PyTorch；仅安装下方 HTTP 原型的 requirements.txt 不包含 PyTorch。

1. 复制并调整源码的 recstore_config.json，使用两个本地 gRPC 分片和独立 KV 目录。训练 64 用户、64 物品的 16 维 MF 模型，合成样本 2048 条，按 ID 模 4 是否相等生成标签。每批 pull、求导、update，由 PS 执行 SGD。
2. 第 192 步调用 save_sparse_checkpoint 保存分片及 manifest.json，记录全表摘要和全部用户物品对的预测。停止训练 PS 和客户端。
3. 检查模型定义、分片名称与大小。新 PS 用指定版本目录启动恢复，on_missing=fail；新客户端只注册表，不初始化权重。训练损失须下降，恢复前后参数摘要和 4096 个预测须完全一致。结束后关闭本次启动的进程。

每次创建独立的 data/native/mf-*/ 目录。完整运行的 report.json 包含快照绝对路径、分片大小、损失和误差。train/ 和 serve/ 分别保存配置、ps.log、worker.log 和 result.json。训练损失只用于验证参数更新，不代表泛化表现。

使用同一个终端单独恢复推理（将路径替换为输出的实际版本目录）：

```bash
python native_flow.py --restore /path/to/step-00000192 --user 0 --item 4
```

只需该版本的 manifest.json 和两个分片文件，不读取训练进程的预测记录。用户和物品 ID 范围均为 0–63；本模式执行一次批量推理并打印指定结果，不常驻。

## 旧版 HTTP 原型（不加 --native）

独立课程项目，使用合成数据即可运行，无需 GPU。Python 3.11+，在项目根目录运行：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python start.py
```

另开终端执行 `.venv/bin/python demo.py`。脚本会创建两个新版本、改动本地路由，最后切回本次创建的基线。Ctrl+C 停止。默认数据目录为 data/，用 FLOW_DATA 指定独立目录。

## 演示

打开 http://127.0.0.1:8710/docs 操作控制面，其他服务也有各自的 /docs。

| 进程 | 端口 | 职责 |
| --- | --- | --- |
| control | 8710 | 本机固定端口注册、健康探测、上下线、流程部署与执行记录 |
| parameter | 8711 | PS 生命周期和参数读写 |
| archive | 8712 | 快照读写、SHA-256 校验、SQLite 版本目录 |
| experiment | 8713 | 用户稳定分桶、在线预测、合成请求回放、SQLite 路由和指标 |
| observability | 8714 | 原生与自定义打点、质量统计、指标查询 |
| gateway | 8715 | 多机房路由、故障转移、隔离演练、流量统计 |

启动器探活后调用 POST /register/{name} 注册实例。GET /services 查看状态；PUT /services/archive?enabled=false 禁止经注册中心发现归档服务，再执行 publish，GET /runs 可见失败节点。改回 true 恢复。下线不终止进程，不阻止直接访问服务端口。仅供可信本机演示，无鉴权。

### 流程引擎

内置顺序工作流引擎，不依赖外部调度平台。每次执行固定最新修订，按白名单解析服务和动作，通过 HTTP 调用，合并各节点输出，出错即停，不自动撤销已完成的步骤。GET /flows 查看定义，POST /flows/{name}/run 提交 JSON 变量。

1. backup：传 {"epochs":1}，训练后从参数后端读回，再保存为不可变快照。记下返回的 version。
2. publish：传 {"version":1,"percent":100}，下载、校验、恢复、检查，最后切换基线。版本号以实际返回值为准。
3. 再执行 backup，传 {"epochs":12}，然后 publish 新版本，percent 设为 50。向 8713 的 POST /predict 传 {"user":0,"item":4}。同一用户固定分桶，比例是目标值而非精确请求占比。
4. evaluate：传 {}，回放 2048 条合成请求，按版本记录 LogLoss。标签规则是用户与物品 ID 模 4 相等，ID 均在 0 到 63。这是功能演示，不是线上 CTR 或独立测试集的效果结论。
5. 不重启服务，动态部署并运行回滚流程，指定已知稳定版本：

```bash
curl -X PUT localhost:8710/flows/rollback -H 'Content-Type: application/json' \
  -d '{"steps":["archive.load","parameter.restore","experiment.route"]}'
curl localhost:8710/flows/rollback/run -H 'Content-Type: application/json' \
  -d '{"version":1,"percent":100}'
```

再次 PUT 同名流程产生新修订。仅恢复不切流时可部署 steps 为 ["archive.load","parameter.restore","parameter.check"] 的流程。重启后启动器会按已有路由重新加载活跃版本。

## 可选后端

- 默认使用内存参数和本地文件。接 S3/MinIO：预建独立桶，设置 FLOW_BUCKET、FLOW_S3_ENDPOINT 和标准 AWS 凭证环境变量。切换后端时使用单独的 FLOW_DATA。
- 接 RecStore：在装好 PyTorch 和 RecStore 原生扩展的环境中启动独立测试 PS，设置 RECSTORE_CONFIG 为对应配置绝对路径，确保能导入 recstore.KVClient，再设置 FLOW_PS=recstore 启动。使用专用空实例，避免覆盖已有键。适配器使用 init_data、push 和 pull，表 recstoreflow_demo，槽 0 用于训练结果暂存，槽 1–1000 为版本，每槽 128 行、8 维 float32。
- 快照是小表 JSON 导出，不是原生分片 checkpoint，不含优化器状态。训练在 NumPy 中完成，PS 负责保存结果和推理读取。真实 PS 与 S3 需要在对应环境另行联调。
