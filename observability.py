import logging
import threading
import time
from contextlib import asynccontextmanager
from queue import Empty, Queue
from typing import Annotated, Literal

from fastapi import Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field, FiniteFloat

import metric_store as store
from applications import KEY, Source, applications
from common import database, service
from telemetry import TRAIN, IDC, ENV

buffer = Queue(maxsize=100000)
counts = dict(accepted=0, written=0, failed=0, rejected=0)
guard = threading.Lock()


def writer(stop):
    initialized = False
    while not stop.is_set() or not buffer.empty():
        batch = []
        deadline = time.monotonic()+.5
        while len(batch) < 10000:
            try:
                batch.append(buffer.get(timeout=max(0, deadline-time.monotonic())))
            except Empty:
                break
        try:
            if not initialized:
                store.setup()
                initialized = True
            if batch:
                store.write(batch)
            counts["written"] += len(batch)
            counts["error"] = None
        except Exception as error:
            logging.exception("Metric storage unavailable")
            counts["failed"] += len(batch)
            counts["error"] = type(error).__name__
            initialized = False
            stop.wait(2)


@asynccontextmanager
async def lifespan(app):
    stop = threading.Event()
    thread = threading.Thread(target=writer, args=(stop,), daemon=True)
    thread.start()
    yield
    stop.set()
    thread.join(timeout=5)


app = service("observability", lifespan)


@app.get("/healthz")
def health():
    return {**counts, "buffered": buffer.qsize(), "storage": "ClickHouse" if store.URL else "SQLite"}


class Metric(Source):
    instance: str = Field(default="default", pattern=KEY)
    idc: str = Field(default=IDC, pattern=KEY)
    env: str = Field(default=ENV, pattern=KEY)
    stamp: int = Field(default_factory=lambda: time.time_ns()//1000, gt=0, lt=10**16)
    name: str = Field(min_length=1, max_length=400)
    value: FiniteFloat = Field(ge=-1e100, le=1e100)
    kind: Literal["counter","gauge","histogram","request"] = "gauge"
    unit: str = Field(default="", max_length=32)
    status: int = Field(default=0, ge=0, le=599)


def accept(rows):
    keys = {item["appkey"] for item in applications()}
    for row in rows:
        if row.appkey not in keys:
            raise HTTPException(422, "未注册的 AppKey")
        if row.kind == "request" and (row.status < 100 or row.value < 0):
            raise HTTPException(422, "请求需要有效状态码和非负耗时")
    with guard:
        if buffer.qsize()+len(rows) > buffer.maxsize:
            counts["rejected"] += len(rows)
            raise HTTPException(503, "指标队列已满")
        for row in rows:
            buffer.put_nowait(row)
        counts["accepted"] += len(rows)
    return {"accepted": len(rows)}


@app.post("/v1/metrics")
def metric(row: Metric):
    return accept([row])


@app.post("/v1/metrics/batch")
def batch(rows: Annotated[list[Metric], Body(min_length=1, max_length=2000)]):
    return accept(rows)


class Native(BaseModel):
    table_name: str = Field(max_length=96)
    unique_id: str = Field(max_length=512)
    metric_name: str = Field(min_length=1, max_length=96)
    metric_value: FiniteFloat = Field(ge=-1e100, le=1e100)
    timestamp_us: int = Field(gt=0, lt=10**16)
    source: str = Field(max_length=96)


@app.post("/report")
@app.post("/report/{source_id}")
def report(body: Native | list[Native], source_id: str = ""):
    tags = {"appkey": TRAIN, "service": "parameter"}
    if source_id:
        with database("control") as db:
            source = db.execute("SELECT * FROM sources WHERE source_id=?", (source_id,)).fetchone()
        if not source:
            raise HTTPException(404, "Unknown source")
        tags = dict(source)
    rows = body if isinstance(body, list) else [body]
    if not 1 <= len(rows) <= 2000:
        raise HTTPException(422, "每批 1 至 2000 条")
    from telemetry import native_fields
    return accept([Metric(**tags, **native_fields(row.model_dump())) for row in rows])


def scope(seconds: int = Query(3600, ge=10, le=604800), appkey: str = "", service: str = "",
          instance: str = "", idc: str = "", env: str = "", job: str = "", name: str = "",
          kind: str = "", unit: str = ""):
    return dict(locals(), end=time.time_ns()//1000, quality=False)


@app.get("/v1/quality")
def quality(filters=Depends(scope)):
    filters["quality"] = True
    stats = store.stats()
    summary = store.query(filters, stats)[0]
    if not summary["samples"]:
        return {"summary": {"samples": 0}, "services": [], "details": [], "points": []}
    return dict(summary=summary,
                codes=store.query(filters, "status,count(*) AS samples", "status", "samples DESC"),
                services=store.query(filters, "service,"+stats, "service","samples DESC"),
                details=store.query(filters, "service,instance,idc,env,name,"+stats,
                                    "service,instance,idc,env,name","samples DESC"), **store.series(filters))


@app.get("/v1/metrics/catalog")
def catalog(filters=Depends(scope)):
    fields = "service,name,kind,unit"
    return store.query(filters, fields+",count(*) AS samples", fields, "service,name")


@app.get("/v1/metrics/query")
def query(filters=Depends(scope)):
    if not filters["name"] or not filters["service"]:
        raise HTTPException(422, "请指定 service 和 name")
    return store.series(filters)


@app.get("/v1/dimensions")
def dimensions(quality: bool = False, filters=Depends(scope)):
    filters["quality"] = quality
    fields = "service,instance,env,idc,job"
    return store.query(filters, fields, fields, "max(stamp) DESC", limit=2000)
