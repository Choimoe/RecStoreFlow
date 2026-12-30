"""Training worker ownership, input resolution and durable job history."""
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError

from common import database, invoke, service
from native_schema import TrainingOptions
from ps_client import allocate
import telemetry

app = service("training")
native = os.getenv("FLOW_NATIVE") == "1"
with database("training") as db:
    db.execute("""CREATE TABLE IF NOT EXISTS jobs(
        id TEXT PRIMARY KEY, appkey TEXT, started REAL, ended REAL, status TEXT,
        inputs TEXT, result TEXT, error TEXT)""")
    db.execute("UPDATE jobs SET status='interrupted',ended=? WHERE status='running'",(time.time(),))


@app.get("/jobs")
def jobs():
    with database("training") as db:
        return [dict(r) | {"inputs":json.loads(r["inputs"]),"result":json.loads(r["result"])}
                for r in db.execute("SELECT * FROM jobs ORDER BY started DESC LIMIT 200")]


class Refs(BaseModel):
    config_id: int | None = Field(default=None,gt=0)
    dataset_id: int | None = Field(default=None,gt=0)


def resolve(inputs, key):
    refs = Refs.model_validate(inputs)
    preset = invoke("configuration","lookup",{"id":refs.config_id}) if refs.config_id else None
    if preset and preset["appkey"]!=key:
        raise HTTPException(409,"配置所属 AppKey 与当前任务不一致")
    data = invoke("dataset","read",{"id":refs.dataset_id}) if refs.dataset_id else None
    params = preset["params"].copy() if preset else {}
    params.update({k:v for k,v in inputs.items() if k in TrainingOptions.model_fields})
    if not native:
        params.setdefault("embedding_dim",8)
        if params["embedding_dim"]!=8 or params.get("optimizer","SGD")!="SGD":
            raise HTTPException(422,"轻量模式仅支持 8 维 SGD")
    options = TrainingOptions(**params)
    meta = data["meta"] if data else dict(name="synthetic",revision=1,training=options.samples,validation=512)
    if options.epochs*((meta["training"]+options.batch_size-1)//options.batch_size)>10000:
        raise HTTPException(422,"数据集与训练参数组合超过 10000 步")
    code = hashlib.sha256()
    for filename in ("training.py","native_worker.py","native_schema.py"):
        code.update(Path(__file__).with_name(filename).read_bytes())
    lineage = dict(appkey=key,preset=preset,dataset=meta,options=options.model_dump(),
                   backend="native" if native else "local",code_sha256=code.hexdigest())
    return options,lineage,data and data["rows"]


def native_train(token,options,lineage,rows):
    from native_flow import WORKER,worker_env
    source = Path(os.environ["RECSTORE_ROOT"]).resolve()
    build = Path(os.getenv("RECSTORE_BUILD",source/"build")).resolve()
    with allocate(job=token,options=options.model_dump()) as session:
        directory = Path(session["directory"])
        (directory/"lineage.json").write_text(json.dumps(lineage))
        if rows:
            (directory/"dataset.json").write_text(json.dumps(rows))
        env = worker_env(source,directory/"config.json",build)
        with (directory/"worker.log").open("w") as log:
            subprocess.run([sys.executable,WORKER,"train",build/"lib/lib_recstore_ops.so"],
                           cwd=directory,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=180,check=True)
        result = json.loads((directory/"result.json").read_text())
        points = [json.loads(line) for line in (directory/"training.jsonl").read_text().splitlines()]
        perf = {}
        for key in ("step_ms","throughput","checkpoint_ms"):
            samples = [row[key] for row in points if key in row]
            if samples:
                perf[key] = sum(samples)/len(samples)
        return dict(loss=result["after"],curve=result["curve"],validation=result["validation"],perf=perf)


def local_train(options,rows):
    import numpy as np
    rng = np.random.default_rng(options.seed)
    weights = rng.normal(0,options.init_std,(128,8))
    if not rows:
        ids = rng.permutation(4096)
        def examples(ids):
            return [(i//64,i%64,int(i//64%4==i%4)) for i in ids]
        rows = {"train":examples(ids[:options.samples]),"validation":examples(ids[-512:])}
    def evaluate(split):
        u,i,y = np.array(rows[split]).T
        logits = (weights[u]*weights[i+64]).sum(axis=1)
        loss = np.mean(np.logaddexp(0,logits)-y*logits)
        return float(loss),float(np.mean((logits>=0)==y))
    curve = [evaluate("train")[0]]
    train_array=np.array(rows["train"])
    for _ in range(options.epochs):
        order = rng.permutation(len(rows["train"]))
        for i in range(0,len(order),options.batch_size):
            u,v,y = train_array[order[i:i+options.batch_size]].T
            v += 64
            left,right = weights[u],weights[v]
            residual = (y-1/(1+np.exp(-np.clip((left*right).sum(axis=1),-60,60))))[:,None]
            gradient = np.zeros_like(weights)
            np.add.at(gradient,u,residual*right)
            np.add.at(gradient,v,residual*left)
            if options.clip_norm:
                gradient *= min(1,options.clip_norm/(np.linalg.norm(gradient)+1e-12))
            weights += options.learning_rate*gradient
        curve.append(evaluate("train")[0])
    val,accuracy = evaluate("validation")
    snapshot = invoke("parameter","snapshot",dict(weights=weights.astype("float32").tolist()))
    return dict(snapshot,curve=curve,loss=curve[-1],validation=dict(val_loss=val,accuracy=accuracy))


@app.post("/train")
def train(inputs: dict):
    key = telemetry.context.get()["appkey"]
    try:
        options,lineage,rows = resolve(inputs,key)
    except ValidationError as exc:
        raise HTTPException(422,str(exc)) from exc
    token = uuid4().hex
    with database("training") as db:
        db.execute("INSERT INTO jobs VALUES(?,?,?,NULL,'running',?,'{}',NULL)",
                   (token,key,time.time(),json.dumps(lineage)))
    status,result,error = "failed",{},None
    try:
        output = native_train(token,options,lineage,rows) if native else local_train(options,rows)
        result = {k:v for k,v in output.items() if k!="weights"}
        status = "completed"
        return dict(output,training=token,epochs=options.epochs,config=options.model_dump(),lineage=lineage)
    except HTTPException as exc:
        error = str(exc.detail)
        raise
    except Exception as exc:
        error = f"任务 {token} 失败，{type(exc).__name__}，请查看 worker.log"
        raise HTTPException(500,error) from exc
    finally:
        with database("training") as db:
            db.execute("UPDATE jobs SET ended=?,status=?,result=?,error=? WHERE id=?",
                       (time.time(),status,json.dumps(result),error,token))
