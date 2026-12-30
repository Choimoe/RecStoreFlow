# 数据集与训练任务

[返回首页](../README.md)

## 从数据到模型

1. 在[数据集管理](http://127.0.0.1:8710/#datasets)选择「导入数据」。可直接点击「填入示例」，也可导入 CSV 或 Parquet。用户、物品 ID 范围都是 0–63，每个组合仅允许出现一次，标签为 0 或 1。可选 split 列接受 train 和 validation。省略该列时将末尾 floor(N/5) 条留作验证，至少一条。两组都必须非空。
2. 在[配置中心](http://127.0.0.1:8710/#configs)选择线下应用，发布训练配置。同名且同 AppKey 的每次保存都增加修订号。回滚会把选定内容发布成新修订，已有任务和工作流的固定版本不会随之改变。
3. 在[训练任务](http://127.0.0.1:8710/#train)新建训练，选择配置版本和数据集版本，可以再调整单次任务参数。使用导入数据时读取全部训练行，samples 只控制内置合成数据。任务程序按实际行数计算训练步数。验证数据只有一类标签时 AUC 为空。
4. 勾选两个已完成任务比较曲线、验证指标、参数、吞吐、步耗时和 Checkpoint 耗时。性能数据为原生 Worker 各次打点的算术平均值，旧任务缺少的项显示为横线。复用任务可带回原配置和数据集。模型详情中的 training.lineage 保存了参数、配置版本、数据摘要以及训练代码摘要。代码摘要覆盖训练服务入口、所选后端与模型定义，原生模式还包括 Worker，不包含 RecStore 二进制。
5. 从模型仓库发布，网关并行恢复同一版本的三套推理 Worker。现有实验回放仍使用合成标签，导入数据的效果请看对应训练任务的验证指标。

```csv
user,item,label,split
0,1,1,train
1,3,0,train
2,4,1,validation
3,4,0,validation
```

## HDFS、Parquet 与导入前预览

安装 requirements.txt 中的 PyArrow。数据集服务使用 PATH 中的 `hdfs` 命令和当前账号的 Hadoop 配置，需要具备列目录和读取文件的权限。下面的集群名和目录仅为示例，请替换成实际授权的导入根目录，再启动服务。

```bash
source .venv/bin/activate
export FLOW_HDFS_IMPORT=hdfs://cluster/user/rec/ctr
python start.py --native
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

在隔离部署执行 `python tests/check_datasets.py http://127.0.0.1:8710` 检查预览、导入及快照。追加一个完整 HDFS 目录 URI 可测试训练归档。该目录应包含按路径排序的两个 Parquet 文件，user 均为 1，item 分别为 0–19、20–39，label 为 item 对 2 取余，不带 split。测试会创建数据版本和模型。

## 工作流接口

管理端口 8710 提供 GET /inspect/configs、/inspect/datasets、/inspect/jobs，以及 POST /manage/configs、/manage/rollback、/manage/datasets、/manage/preview 和 /manage/read。配置和数据版本均以响应的 id 引用，revision 是同名实体中的序号。以下请求在已启动的环境创建配置和数据集，然后发起训练与归档。

```python
import requests

root = "http://127.0.0.1:8710"


def post(path, **payload):
    result = requests.post(root + path, json=payload, timeout=270)
    result.raise_for_status()
    return result.json()


config = post(
    "/manage/configs", name="mf-small", appkey="recflow.train", params={"epochs": 2, "learning_rate": 0.05}
)
dataset = post(
    "/manage/datasets", name="clicks", source="csv", content="user,item,label\n0,0,1\n1,0,0\n2,2,1\n3,1,0\n"
)
result = post("/flows/backup/run", config_id=config["id"], dataset_id=dataset["id"])
print(result["result"]["version"])
```

新工作流的 params 支持 config_id 和 dataset_id。参数优先级为运行时参数、工作流参数、配置修订、系统默认值。自定义应用通过 X-AppKey 指定，必须与所选配置一致。训练的客户端和训练指标归入 training，推理客户端指标归入 inference，服务端和进程资源归入 parameter。旧指标保留原来的服务名称。

隔离环境验收命令为 `python tests/check_training.py http://127.0.0.1:8710`。它会创建两个数据版本、发布与回滚配置、训练两个模型并切换线上路由，只能用于可丢弃的测试环境。

## 可复现训练

训练对话框与流程节点共享以下参数。以下示例在原生模式下调用已部署的 backup 流程，返回训练 ID 和模型版本。轻量模式请改用 8 维向量和 SGD。

```bash
curl -s localhost:8710/flows/backup/run -H 'Content-Type: application/json' -d '{
  "epochs":8,"batch_size":32,"optimizer":"AdamW","learning_rate":0.015,
  "embedding_dim":32,"init_std":0.2,"seed":101,"samples":2048,
  "clip_norm":2,"ps_threads":4,"log_interval":4
}'
```

内置任务为 CPU MF 和合成数据，64 用户 × 64 物品。随机种子控制初始化、数据划分和批次打乱。从 4096 个唯一组合中留出 512 个验证组合，其余选取 samples 个训练组合。比较模型时固定 seed。支持 SGD、AdamW、RowWiseAdagrad。embedding_dim 可选 8、16、32、64、128。使用每批 BCE 总和求导，clip_norm=0 不裁剪，梯度范数在裁剪前记录。ps_threads 是 KV 配置的 num_threads，不代表实际进程线程数。每 log_interval 步及每轮结束记录一次区间统计。吞吐不含验证和存档，稀疏提交子项来自 RecStoreClient.consume_perf_stats。单次最多 10000 步，原生训练 Worker 超时 180 秒。配置写入原生 Manifest 的 extra.training，旧快照仍按原 16 维 SGD 设置恢复。
