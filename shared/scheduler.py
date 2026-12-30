"""Single-host K8s simulator. Admission and reservations share one SQLite transaction."""

import json
import os
import time
from datetime import datetime
from uuid import uuid4

import psutil
from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError

from shared import telemetry
from shared.storage import database

SITES = {"bj": ("北京", "idc-a"), "sh": ("上海", "idc-b"), "gz": ("广州", "idc-c")}
ACTIVE = ("queued", "starting", "running", "stopping")
RESERVED = "status IN ('starting','running','stopping')"
FIELDS = ("cpu", "memory", "gpu")


class Resources(BaseModel):
    cpu: int = Field(ge=1, le=4096)
    memory: int = Field(ge=1, le=65536)
    gpu: int = Field(ge=0, le=512)


class Spec(Resources):
    creator: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    parent: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")


def initialize():
    with database("scheduler") as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS queues(name TEXT PRIMARY KEY,tenant TEXT,site TEXT,idc TEXT,cpu INTEGER,memory INTEGER,gpu INTEGER);
        CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,kind TEXT,queue TEXT,creator TEXT,appkey TEXT,parent TEXT,
        version INTEGER,created REAL,started REAL,ended REAL,status TEXT,cpu INTEGER,memory INTEGER,gpu INTEGER,
        owner INTEGER,inputs TEXT,output TEXT DEFAULT '{}',message TEXT DEFAULT '',pids TEXT DEFAULT '[]',logdir TEXT);
        CREATE INDEX IF NOT EXISTS pending ON tasks(queue,status);
        CREATE TABLE IF NOT EXISTS events(task TEXT,ts REAL,msg TEXT);
        CREATE INDEX IF NOT EXISTS history ON events(task,ts);
        CREATE TABLE IF NOT EXISTS samples(task TEXT,ts REAL,seconds REAL,rss REAL,cores REAL);
        CREATE INDEX IF NOT EXISTS usage ON samples(task,ts);
        """)
        for site, (city, idc) in SITES.items():
            for tenant in ("recstore-training", "recstore-inference"):
                db.execute(
                    "INSERT OR IGNORE INTO queues VALUES(?,?,?,?,16,64,4)",
                    (site + "-" + tenant, tenant, city, idc),
                )


def usage(db, name):
    return dict(
        db.execute(
            f"""SELECT coalesce(sum(cpu),0) cpu,coalesce(sum(memory),0) memory,
        coalesce(sum(gpu),0) gpu FROM tasks WHERE queue=? AND {RESERVED}""",
            (name,),
        ).fetchone()
    )


def queue(db, name):
    row = db.execute("SELECT * FROM queues WHERE name=?", (name,)).fetchone()
    if not row:
        raise HTTPException(422, "队列不存在")
    return dict(row)


def event(db, token, msg):
    db.execute("INSERT INTO events VALUES(?,?,?)", (token, time.time(), msg))


def get(db, token):
    row = db.execute("SELECT * FROM tasks WHERE id=?", (token,)).fetchone()
    if not row:
        raise HTTPException(404, "实验不存在")
    return dict(row)


def describe(row):
    task = dict(row)
    stamp = datetime.fromtimestamp(task["created"]).strftime("%Y%m%d%H%M%S%f")
    task["name"] = f"recstoreflow-{task['kind']}-mf-v{task['version']}-{stamp}"
    task["tenant"] = "recstore-" + task["kind"]
    return task


def submit(kind, body, inputs, version=None):
    training = kind == "training"
    site = "bj" if training else next(k for k, v in SITES.items() if v[1] == telemetry.IDC)
    name = body.get(kind + "_queue") or site + "-recstore-" + kind
    if not isinstance(name, str):
        raise HTTPException(422, "队列名称无效")
    try:
        spec = Spec(
            creator=body.get("creator", "alice" if training else "bob"),
            parent=body.get("parent"),
            cpu=body.get(kind + "_cpu", 4 if training else 2),
            memory=body.get(kind + "_memory", 8 if training else 4),
            gpu=body.get(kind + "_gpu", int(training)),
        )
    except ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
    token = uuid4().hex
    with database("scheduler") as db:
        db.execute("BEGIN IMMEDIATE")
        q = queue(db, name)
        if q["tenant"] != "recstore-" + kind or (not training and q["idc"] != telemetry.IDC):
            raise HTTPException(422, "队列与任务租户或机房不匹配")
        if any(getattr(spec, k) > q[k] for k in FIELDS):
            raise HTTPException(422, "资源申请超过队列交付量")
        if training:
            version = db.execute(
                "SELECT coalesce(max(version),0)+1 FROM tasks WHERE kind='training'"
            ).fetchone()[0]
        db.execute(
            """INSERT INTO tasks(id,kind,queue,creator,appkey,parent,version,created,status,cpu,memory,gpu,owner,inputs)
            VALUES(?,?,?,?,?,?,?,?,'queued',?,?,?,?,?)""",
            (
                token,
                kind,
                name,
                spec.creator,
                telemetry.context.get()["appkey"],
                spec.parent,
                version,
                time.time(),
                spec.cpu,
                spec.memory,
                spec.gpu,
                os.getpid(),
                json.dumps(inputs),
            ),
        )
        event(db, token, "提交到 " + name)
    deadline = time.monotonic() + (55 if training else 20)
    try:
        while True:
            with database("scheduler") as db:
                db.execute("BEGIN IMMEDIATE")
                check(db, token)
                first = db.execute(
                    "SELECT id FROM tasks WHERE queue=? AND status='queued' ORDER BY rowid LIMIT 1", (name,)
                ).fetchone()
                used = usage(db, name)
                q = queue(db, name)
                if first and first[0] == token and all(used[k] + getattr(spec, k) <= q[k] for k in FIELDS):
                    db.execute(
                        "UPDATE tasks SET status='starting',started=? WHERE id=?", (time.time(), token)
                    )
                    event(db, token, "已分配资源，准备启动")
                    return token, q["idc"]
            if time.monotonic() > deadline:
                raise HTTPException(503, "队列等待超时，可恢复实验重试")
            time.sleep(0.25)
    except Exception as exc:
        finish(token, "failed", str(exc))
        raise


def check(db, token):
    status = db.execute("SELECT status FROM tasks WHERE id=?", (token,)).fetchone()[0]
    if status not in ("queued", "starting", "running"):
        raise HTTPException(409, "实验已停止")


def poll(token, msg=None):
    with database("scheduler") as db:
        check(db, token)
        if msg:
            event(db, token, msg)


def sample(db, task):
    now = time.time()
    procs = [psutil.Process(pid) for pid in json.loads(task["pids"])]
    times = [p.cpu_times() for p in procs]
    seconds = sum(t.user + t.system for t in times)
    rss = sum(p.memory_info().rss for p in procs) / 1048576
    prev = db.execute(
        "SELECT ts,seconds FROM samples WHERE task=? ORDER BY ts DESC LIMIT 1", (task["id"],)
    ).fetchone()
    cores = max(0, (seconds - prev[1]) / (now - prev[0])) if prev and now > prev[0] else None
    db.execute(
        "INSERT INTO samples VALUES(?,?,?,?,?)",
        (task["id"], now, seconds, round(rss, 1), round(cores, 3) if cores is not None else None),
    )
    db.execute(
        "DELETE FROM samples WHERE task=? AND ts <= (SELECT ts FROM samples WHERE task=? ORDER BY ts DESC LIMIT 1 OFFSET 300)",
        (task["id"], task["id"]),
    )


def running(token, pids=None, directory=None, output=None):
    with database("scheduler") as db:
        db.execute("BEGIN IMMEDIATE")
        check(db, token)
        db.execute(
            "UPDATE tasks SET status='running',pids=?,logdir=?,output=? WHERE id=?",
            (
                json.dumps(pids or [os.getpid()]),
                str(directory) if directory else None,
                json.dumps(output or {}),
                token,
            ),
        )
        event(db, token, "进程已启动" if pids else "在共享服务进程中运行")
        try:
            sample(db, get(db, token))
        except psutil.Error:
            pass


def finish(token, status, message="", output=None):
    with database("scheduler") as db:
        db.execute("BEGIN IMMEDIATE")
        task = get(db, token)
        if task["status"] not in ACTIVE:
            return task["status"]
        if task["status"] == "stopping":
            status, message = "stopped", "训练已取消"
        if status == "completed" and not task["logdir"]:
            try:
                sample(db, task)
            except psutil.Error:
                pass
        db.execute(
            "UPDATE tasks SET status=?,ended=?,message=?,output=? WHERE id=?",
            (
                status,
                time.time(),
                message,
                json.dumps(output) if output is not None else task["output"],
                token,
            ),
        )
        event(db, token, message or status)
        return status


def archived(token, version, location):
    with database("scheduler") as db:
        if not db.execute("SELECT 1 FROM tasks WHERE id=? AND kind='training'", (token,)).fetchone():
            return
        task = get(db, token)
        result = json.loads(task["output"]) | dict(version=version, checkpoint=location)
        db.execute("UPDATE tasks SET version=?,output=? WHERE id=?", (version, json.dumps(result), token))
        event(db, token, f"已归档为 V{version}")


def observe():
    with database("scheduler") as db:
        rows = db.execute(
            "SELECT * FROM tasks WHERE status IN ('queued','starting','running','stopping')"
        ).fetchall()
    for row in rows:
        try:
            owner = psutil.Process(row["owner"])
            if owner.create_time() > row["created"] + 1 or owner.status() == psutil.STATUS_ZOMBIE:
                raise psutil.NoSuchProcess(owner.pid)
        except psutil.NoSuchProcess:
            finish(row["id"], "interrupted", "所属服务已退出")
            continue
        if row["status"] == "running":
            try:
                with database("scheduler") as db:
                    sample(db, row)
            except psutil.NoSuchProcess:
                # Training can finish between the worker's exit and result collection.
                if row["kind"] == "inference":
                    finish(row["id"], "interrupted", "推理进程已退出")


def recovery_plan(version):
    """Replay the last successfully loaded configuration of each non-removed replica."""
    with database("scheduler") as db:
        replicas = db.execute(
            """SELECT * FROM tasks WHERE rowid IN (
            SELECT max(rowid) FROM tasks WHERE kind='inference' AND version=? AND pids!='[]'
            GROUP BY queue)""",
            (version,),
        ).fetchall()
    return [
        dict(
            inference_queue=r["queue"],
            inference_cpu=r["cpu"],
            inference_memory=r["memory"],
            inference_gpu=r["gpu"],
            creator=r["creator"],
            parent=r["id"],
            appkey=r["appkey"],
        )
        for r in replicas
        if r["status"] != "stopped"
    ]
