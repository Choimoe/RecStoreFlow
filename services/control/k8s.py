"""Management API for the simulated cluster."""

import json
import logging
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import requests
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from shared import scheduler as cluster
from shared import telemetry
from shared.http import invoke
from shared.storage import database

from . import registry, workflows


@asynccontextmanager
async def lifespan(app):
    cluster.initialize()
    cluster.observe()
    stop = threading.Event()

    def monitor():
        while not stop.wait(2):
            try:
                cluster.observe()
            except Exception:
                logging.exception("Experiment monitor failed")

    thread = threading.Thread(target=monitor, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=3)


router = APIRouter(prefix="/k8s", lifespan=lifespan)


@router.get("/queues")
def queues():
    with database("scheduler") as db:
        return [
            dict(q)
            | dict(
                scheduled=cluster.usage(db, q["name"]),
                waiting=db.execute(
                    "SELECT count(*) FROM tasks WHERE queue=? AND status='queued'", (q["name"],)
                ).fetchone()[0],
            )
            for q in db.execute("SELECT * FROM queues ORDER BY tenant DESC,name")
        ]


@router.put("/queues/{name}")
def resize(name: str, resources: cluster.Resources):
    with database("scheduler") as db:
        db.execute("BEGIN IMMEDIATE")
        cluster.queue(db, name)
        scheduled = cluster.usage(db, name)
        waiting = db.execute(
            "SELECT max(cpu) cpu,max(memory) memory,max(gpu) gpu FROM tasks WHERE queue=? AND status='queued'",
            (name,),
        ).fetchone()
        if any(getattr(resources, k) < max(scheduled[k], waiting[k] or 0) for k in cluster.FIELDS):
            raise HTTPException(409, "交付量不能小于已调度量或单个排队任务的申请量")
        db.execute(
            "UPDATE queues SET cpu=?,memory=?,gpu=? WHERE name=?",
            (resources.cpu, resources.memory, resources.gpu, name),
        )
        return cluster.queue(db, name)


@router.get("/experiments")
def experiments(tenant: str = "", queue: str = "", status: str = "", offset: int = 0):
    with database("scheduler") as db:
        return [
            cluster.describe(row)
            for row in db.execute(
                """SELECT id,kind,queue,creator,appkey,parent,version,created,started,ended,status,cpu,memory,gpu,message FROM tasks
            WHERE (?='' OR 'recstore-'||kind=?) AND (?='' OR queue=?) AND (?='' OR status=?)
            ORDER BY created DESC LIMIT 100 OFFSET ?""",
                (tenant, tenant, queue, queue, status, status, offset),
            )
        ]


@router.get("/experiments/{token}")
def detail(token: str):
    with database("scheduler") as db:
        item = cluster.describe(cluster.get(db, token))
        for k in ("inputs", "output", "pids"):
            item[k] = json.loads(item[k])
        item["events"] = [
            dict(r) for r in db.execute("SELECT ts,msg FROM events WHERE task=? ORDER BY ts", (token,))
        ]
        item["samples"] = [
            dict(r) for r in db.execute("SELECT ts,cores,rss FROM samples WHERE task=? ORDER BY ts", (token,))
        ]
    directory = item.pop("logdir")
    item["logs"] = {}
    if directory:
        for name in ("worker.log", "ps.log", "training.jsonl"):
            try:
                with (Path(directory) / name).open("rb") as f:
                    f.seek(max(0, f.seek(0, 2) - 8192))
                    item["logs"][name] = f.read().decode(errors="replace")
            except OSError:
                pass
    return item


@router.post("/experiments/{token}/stop")
def stop(token: str):
    with database("scheduler") as db:
        db.execute("BEGIN IMMEDIATE")
        row = cluster.get(db, token)
        if row["status"] not in cluster.ACTIVE:
            raise HTTPException(409, "实验已结束")
        if row["status"] == "queued":
            db.execute("UPDATE tasks SET status='stopped',ended=? WHERE id=?", (time.time(), token))
            cluster.event(db, token, "取消排队")
            return {"status": "stopped"}
        if row["kind"] == "training":
            db.execute("UPDATE tasks SET status='stopping' WHERE id=?", (token,))
            cluster.event(db, token, "请求停止训练")
            return {"status": "stopping"}
        if row["status"] == "starting":
            raise HTTPException(409, "正在加载模型，请在启动完成后停止")
        idc = cluster.queue(db, row["queue"])["idc"]
    address = registry.resolve("inference", idc)["address"]
    try:
        response = requests.delete(
            f"{address}/instances/{row['version']}", params={"task": token}, timeout=(2, 75)
        )
    except requests.RequestException as exc:
        raise HTTPException(503, "无法卸载副本") from exc
    if not response.ok:
        raise HTTPException(response.status_code, response.json()["detail"])
    return {"status": "stopped"}


class Overrides(BaseModel):
    queue: str | None = None
    creator: str | None = None
    version: int | None = Field(None, ge=1)
    cpu: int | None = None
    memory: int | None = None
    gpu: int | None = None


@router.post("/experiments/{token}/{action}")
def repeat(token: str, action: Literal["clone", "resume"], overrides: Overrides | None = None):
    with database("scheduler") as db:
        row = cluster.get(db, token)
    edits = overrides.model_dump(exclude_none=True) if overrides else {}
    if action == "resume" and (edits or row["status"] not in ("stopped", "failed", "interrupted")):
        raise HTTPException(409, "仅能按原配置恢复已停止、失败或中断的实验")
    kind = row["kind"]
    params = {kind + "_" + k: edits.get(k, row[k]) for k in ("queue", *cluster.FIELDS)}
    params.update(creator=edits.get("creator", row["creator"]), parent=token)
    telemetry.context.get().update(appkey=row["appkey"], explicit=True)
    if kind == "training":
        inputs = json.loads(row["inputs"])
        return workflows.run("backup", inputs["refs"] | inputs["lineage"]["options"] | params, revision=1)
    version = edits.get("version", row["version"])
    snapshot = invoke("archive", "load", {"version": version})
    return invoke("inference", "restore", snapshot | params | {"version": version})
