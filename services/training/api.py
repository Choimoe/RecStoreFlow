"""Training worker ownership, input resolution and durable job history."""

import hashlib
import json
import os
import time
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError

from recstore_runtime.schema import TrainingOptions
from shared import scheduler, telemetry
from shared.http import invoke, service
from shared.settings import PROJECT
from shared.storage import database

app = service("training")
if os.getenv("FLOW_NATIVE") == "1":
    from . import native as backend
else:
    from . import local as backend
with database("training") as db:
    db.execute("""CREATE TABLE IF NOT EXISTS jobs(
        id TEXT PRIMARY KEY, appkey TEXT, started REAL, ended REAL, status TEXT,
        inputs TEXT, result TEXT, error TEXT)""")
    db.execute("UPDATE jobs SET status='interrupted',ended=? WHERE status='running'", (time.time(),))


@app.get("/jobs")
def jobs():
    with database("training") as db:
        return [
            dict(r) | {"inputs": json.loads(r["inputs"]), "result": json.loads(r["result"])}
            for r in db.execute("SELECT * FROM jobs ORDER BY started DESC LIMIT 200")
        ]


class Refs(BaseModel):
    config_id: int | None = Field(default=None, gt=0)
    dataset_id: int | None = Field(default=None, gt=0)


def resolve(inputs, key):
    refs = Refs.model_validate(inputs)
    preset = invoke("configuration", "lookup", {"id": refs.config_id}) if refs.config_id else None
    if preset and preset["appkey"] != key:
        raise HTTPException(409, "配置所属 AppKey 与当前任务不一致")
    data = invoke("dataset", "read", {"id": refs.dataset_id}) if refs.dataset_id else None
    params = preset["params"].copy() if preset else {}
    params.update({k: v for k, v in inputs.items() if k in TrainingOptions.model_fields})
    if backend.NAME == "local":
        params.setdefault("embedding_dim", 8)
        if params["embedding_dim"] != 8 or params.get("optimizer", "SGD") != "SGD":
            raise HTTPException(422, "轻量模式仅支持 8 维 SGD")
    options = TrainingOptions(**params)
    meta = (
        data["meta"] if data else dict(name="synthetic", revision=1, training=options.samples, validation=512)
    )
    if options.epochs * ((meta["training"] + options.batch_size - 1) // options.batch_size) > 10000:
        raise HTTPException(422, "数据集与训练参数组合超过 10000 步")
    code = hashlib.sha256()
    runtime = PROJECT / "recstore_runtime"
    files = [Path(__file__), Path(backend.__file__), runtime / "schema.py"]
    if backend.NAME == "native":
        files.append(runtime / "worker.py")
    for path in files:
        code.update(path.read_bytes())
    lineage = dict(
        appkey=key,
        preset=preset,
        dataset=meta,
        options=options.model_dump(),
        backend=backend.NAME,
        code_sha256=code.hexdigest(),
    )
    return options, lineage, data and data["rows"]


@app.post("/train")
def train(inputs: dict):
    key = telemetry.context.get()["appkey"]
    try:
        options, lineage, rows = resolve(inputs, key)
    except ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
    token, idc = scheduler.submit(
        "training", inputs, dict(lineage=lineage, refs=Refs.model_validate(inputs).model_dump())
    )
    lineage["idc"] = idc
    status, result, error = "failed", {}, None
    try:
        with database("training") as db:
            db.execute(
                "INSERT INTO jobs VALUES(?,?,?,NULL,'running',?,'{}',NULL)",
                (token, key, time.time(), json.dumps(lineage)),
            )
        output = backend.train(token, options, lineage, rows)
        result = {k: v for k, v in output.items() if k != "weights"}
        if scheduler.finish(token, "completed", "训练完成", result) == "stopped":
            raise HTTPException(409, "实验已停止")
        status = "completed"
        return dict(
            output, training=token, epochs=options.epochs, config=options.model_dump(), lineage=lineage
        )
    except HTTPException as exc:
        error = str(exc.detail)
        raise
    except Exception as exc:
        error = f"任务 {token} 失败，{type(exc).__name__}，请查看 worker.log"
        raise HTTPException(500, error) from exc
    finally:
        if status != "completed":
            status = scheduler.finish(token, status, error)
        with database("training") as db:
            db.execute(
                "UPDATE jobs SET ended=?,status=?,result=?,error=? WHERE id=?",
                (time.time(), status, json.dumps(result), error, token),
            )
