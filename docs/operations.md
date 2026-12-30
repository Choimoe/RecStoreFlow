# 服务观测与容灾演练

[返回首页](../README.md)

## 应用管理与统一可观测性

本地 ClickHouse 配置见 deploy/clickhouse-local.xml，HTTP 监听 127.0.0.1:18123，数据在 data/ch/store。新机器可将官方 clickhouse-common-static 包中的 usr/bin/clickhouse 复制到 data/ch/clickhouse 并赋予执行权限。也可以设置 FLOW_CLICKHOUSE 为已有 ClickHouse 的 HTTP 地址，按需设置 FLOW_CH_USER、FLOW_CH_PASSWORD，启动时省略 --clickhouse。接收端需要创建、写入和查询 recflow_samples 表的权限。Grafana 可连接同一个 ClickHouse 查询此表，旧版专用表的面板 SQL 需要适配。省略 --clickhouse 且未设置 FLOW_CLICKHOUSE 时使用 FLOW_DATA 下的 telemetry.db。切换后端不会搬迁数据。

- [应用管理](http://127.0.0.1:8710/#applications) 中创建应用、修改名称、绑定外部上报来源。AppKey 固定对应线上或线下分组。训练和回放默认 recflow.train，发布和推理默认 recflow.inference。执行工作流或单次预测时可选择应用，API 调用可传 X-AppKey。流程执行记录保留本次选择。AppKey 只标记业务来源，模型、路由和权限没有租户隔离。
- [质量大盘](http://127.0.0.1:8710/#quality) 统计服务端业务写请求，包含工作流入口、下游调用和 HTTP 4xx/5xx。一次端到端请求可能产生多次服务调用。GET、探活、注册、配置修改、指标上报及未到达服务端的连接失败不计入。平均耗时和 TP99、TP999 基于筛选后原始耗时，单位 ms。分位数采用排序后下标 floor(N × p)。样本少于 1000 时 TP999 通常就是最大值。QPS 卡片按整个窗口平均，曲线按时间桶计算，只展示有数据的桶。
- [线下服务打点](http://127.0.0.1:8710/#custom) 和 [线上服务打点](http://127.0.0.1:8710/#onlineMetrics) 按 AppKey、服务、环境、机房、实例、任务或版本筛选，10 秒刷新。训练和 PS 详情仍可查本机历史记录。统一存储从启用时开始接收新样本，保留 7 天。平台内置 PS 读取现有 JSONL 后批量转发，不需要同时开启 remote。训练的 job 是训练 ID，推理的 job 是 V 加版本号。PS 原生数据按进程所属应用归类，共享推理 PS 的内部样本不能按每次请求的 AppKey 拆分。
- [微服务管理](http://127.0.0.1:8710/#services) 查看实例、健康状态和上报丢弃数。新增本机实例时设置独立的 FLOW_INSTANCE、FLOW_IDC、FLOW_ENV，使用相同 FLOW_DATA 和独立端口，启动后登记该端口。例：POST /register/experiment?port=8723。注册读取 /health 的实例身份。解析优先使用启用的默认地址，手动摘除后改用下一个启用的实例。推理网关独立探测同环境下的各机房副本并在故障时切流。观测 SDK 直接发送到 FLOW_OBSERVABILITY，默认 http://127.0.0.1:8714，不经过业务服务发现。

## 接入外部 RecStore 与自定义指标

启用 USE_PERF_REPORT，配置 observability.sinks 包含 remote，observability.remote.endpoint 指向 http://127.0.0.1:8714/report/来源ID。先在应用管理绑定来源 ID 与 AppKey、服务、实例、机房、环境。未带来源 ID 的 /report 默认归入 recflow.train 和 parameter。接收端兼容原生六字段，时间戳使用 Unix 微秒。

```bash
curl -f http://127.0.0.1:8714/report -H 'Content-Type: application/json' \
  -d "{\"table_name\":\"server_latency\",\"unique_id\":\"Get\",\"metric_name\":\"latency_us\",\"metric_value\":12.5,\"timestamp_us\":$(date +%s%6N),\"source\":\"ps\"}"
```

Python 业务进程可直接使用 `shared/telemetry.py`。指标首次写入后自动出现在对应监控分组。Counter 按桶累加增量，Gauge 按桶取均值，Histogram 展示均值与长尾分位数。

```python
from shared.telemetry import Metrics, flush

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
python tests/check_observability.py http://127.0.0.1:8710 http://127.0.0.1:8714
```

## 训练与参数服务监控

仅查看历史日志时，可在项目根目录运行 `FLOW_DATA=data/platform python -m uvicorn services.control.api:app --host 127.0.0.1 --port 8710`。此时仅能使用本地历史记录，其他服务不会启动。同一目录只运行一个控制进程。

- [线下训练大盘](http://127.0.0.1:8710/#offline)：新建训练、选择历史任务、查看训练/验证 LogLoss、验证 AUC、准确率、步耗时、梯度范数、去重率、吞吐和 Checkpoint 耗时。选择下拉框切换指标。可复用内置任务的参数或导出观测 JSON。
- [线上流量大盘](http://127.0.0.1:8710/#traffic)：按路由看预测请求、实测分流、转化与延迟，不混入训练、初始化和回放。
- [参数服务指标](http://127.0.0.1:8710/#ps)：选择训练任务、在线实例或外部日志，搜索指标，点击指标名看均值、最大值、样本数随时间变化。线上分组优先展示在线实例，线下分组优先展示最近训练。PS 端按分片调用计数，包含初始化、检查和评估，不可直接当成业务请求数。CPU 按单核 100% 计，RSS 是整个 PS 进程常驻内存，不是单表参数量。多个分片在同一进程时资源不按分片拆分。

## 接入独立训练任务或 PS

不必将业务模型移入本项目。外部 RecStore 使用支持 `-DUSE_PERF_REPORT=ON` 的构建，分别在 PS 和训练进程启动前配置以下环境变量。路径应分开，每个独立进程建议单独一个日志。下例仅启用本地 JSONL。如果原系统还有其他上报目标，不要直接覆盖其配置。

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

三种输入可任选至少一种，去掉 --follow 一次性导入历史日志。--root 必须与控制服务 FLOW_DATA 一致。跟随模式每 250 ms 读取追加内容，Ctrl+C 停止，不修改外部文件。每次运行创建独立观测记录，从头读取，不续接旧记录。

- --client 和 --ps 使用 RecStore 原生字段 table_name、unique_id、metric_name、metric_value、timestamp_us。按来源、表、阶段、指标聚合，去掉 unique_id 中的请求时间戳。火焰图事件取末尾阶段名。每次接入最多 1024 条不同指标序列，解析失败或超限的样本计入 rejected。
- --training 使用每行一条 JSON，至少有非负整数 step 和一个数值指标。例如 `{"step":100,"epoch":1,"loss":0.42,"val_loss":0.48,"auc":0.79,"accuracy":0.73,"throughput":8560,"gpu_util_pct":86}`。未提供 epoch 时用 step。自定义数值指标可在训练步骤下拉框中选择。没有真实标签时不必填 AUC 或准确率。
- 指标接口：GET /observations 列出任务，GET /observations/{id}?seconds=300 查看时间窗口，seconds=0 查看保留的完整记录。指标点格式为 [Unix 毫秒时间、样本加权平均值、样本数、最大值]，图表最多约 100 个时间桶。训练点最多返回文件末尾 8 MiB 内的最近 10000 条。训练历史表只展示最近 100 行。

平台托管的 PS / Client 文件在采集追平且超过 8 MiB 时截短，SQLite 聚合仍保留。常驻推理的聚合保留约 24 小时。外部导入和已结束任务按目录持久保存，需自行管理磁盘。详细上报有 I/O 和 CPU 成本，本机诊断使用逐条 flush，不能把此模式的吞吐直接视作无打点性能。设置 FLOW_REPORT=0 可关闭托管进程原生上报。无数据时页面显示空值，不用模拟值替代。

## 流量大盘与行为打点

启动后打开 http://127.0.0.1:8710/#traffic 。先发布基线与候选版本，再选择「近 1 分钟」和「生成演示流量」。页面每 2 秒刷新，按路由展示版本目标比例、实际请求占比及转化，点击请求 ID 查看明细。生成器在当前浏览器串行发请求，每批最多 300 次、每秒最多 10 次，切换页面或手动停止后不再发新请求。它不是压测工具。

- 在线：实验服务收到并通过输入校验的 `POST /predict`。包含路由失败、下游调用失败，不含在网关被拦截的请求。延迟从实验服务进入推理逻辑算到获得结果，含服务发现和 PS 调用，不含写打点或浏览器网络开销。
- 演示：`POST /sample` 会真实调用当前推理后端，但成功后自动生成一次曝光，以用户和物品 ID 对 4 的余数是否相等模拟点击。请选「在线请求」排除演示数据。离线 replay、健康检查和模型加载不进入大盘。
- 行为：`POST /predict` 返回 request_id。业务方实际展示后向 `POST /events` 提交 {"request_id":"返回的 ID","event":"exposure"}，点击后以相同 ID 上报 click。重复事件返回 recorded=false，点击早于曝光返回 409。仅预测不计曝光。CTR 按唯一请求计算，没有曝光时不显示数值。
- 统计：`GET /traffic?seconds=300&source=live` 支持 60、300、900、3600 秒和 all、live、demo。按预测完成时间归属，包括后续回传行为。平均 QPS 为窗口请求总数除以窗口秒数，分位数只统计成功请求。SQLite traffic.db 保存演示用户和物品 ID，每次新请求写入时清理超过 24 小时的记录。仅供本地教学，勿直接用于收集真实个人数据。

## 多机房流量治理

启动命令仍为 `python start.py --native`。除了管理服务和存储组件，启动器会启动网关 8715，以及 IDC-A、IDC-B、IDC-C 的参数服务 8711、8721、8731。端口只监听本机。原生模式下每个已发布模型在每个机房各有一个 worker 和一套独立双分片 PS，共用一份已下载、校验的 Checkpoint。两版本需要六套推理进程。普通演示模式也有三个服务进程。旧版 FLOW_PS=recstore 外接单 PS 的演示模式仅使用一个机房。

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
- 独立测试环境有两个活动版本时运行 `python tests/check_failover.py http://127.0.0.1:8710`。脚本会创建测试应用、发送预测和故障演练请求，请与正式环境隔离。

指定来源的预测示例：

```bash
curl localhost:8710/predict -H 'Content-Type: application/json' \
  -d '{"user":1,"item":4,"origin":"idc-b"}'
```
