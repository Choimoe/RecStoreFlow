import logging
import math
import sqlite3
import time
from collections import defaultdict
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from shared.storage import database
from shared.telemetry import ONLINE, Metrics, context

router = APIRouter()
WINDOWS = (60, 300, 900, 3600)
Source = Literal["all", "live", "demo"]

with database("traffic") as conn:
    conn.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS requests(
            request_id TEXT PRIMARY KEY, created REAL NOT NULL, source TEXT NOT NULL,
            route INTEGER, version INTEGER, target INTEGER, user INTEGER, item INTEGER,
            probability REAL, status INTEGER, latency REAL, exposure REAL, click REAL
        );
        CREATE INDEX IF NOT EXISTS requests_time ON requests(created);
    """)
    if "appkey" not in {row["name"] for row in conn.execute("PRAGMA table_info(requests)")}:
        conn.execute("ALTER TABLE requests ADD COLUMN appkey TEXT DEFAULT 'recflow.inference'")


def record(request, source, route, version, status, latency, probability, clicked):
    stamp = time.time()
    token = uuid4().hex
    target = None
    if version is not None:
        target = (
            100
            if not route["candidate"]
            else (route["percent"] if version == route["candidate"] else 100 - route["percent"])
        )
    appkey = (context.get() or {}).get("appkey", ONLINE)
    metrics = Metrics(appkey, "experiment", job=f"V{version}" if version else "")
    metrics.histogram(source + ".inference_ms", latency, unit="ms")
    if probability is not None:
        metrics.gauge(source + ".probability", probability)
    exposed = source == "demo" and status == 200
    if exposed:
        metrics.counter("demo.exposure")
        if clicked:
            metrics.counter("demo.click")
    try:
        with database("traffic") as conn:
            conn.execute(
                "INSERT INTO requests VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    token,
                    stamp,
                    source,
                    route.get("id"),
                    version,
                    target,
                    request.user,
                    request.item,
                    probability,
                    status,
                    latency,
                    stamp if exposed else None,
                    stamp if exposed and clicked else None,
                    appkey,
                ),
            )
            conn.execute("DELETE FROM requests WHERE created < ?", (stamp - 86400,))
    except sqlite3.Error:
        logging.exception("Unable to record inference telemetry")
        return None
    return token


class Feedback(BaseModel):
    request_id: str = Field(pattern="^[0-9a-f]{32}$")
    event: Literal["exposure", "click"]


@router.post("/events")
def feedback(event: Feedback):
    with database("traffic") as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM requests WHERE request_id=?", (event.request_id,)).fetchone()
        if not row:
            raise HTTPException(404, "请求不存在或已过期")
        if row["status"] != 200 or row["source"] != "live":
            raise HTTPException(409, "仅成功的在线请求可回传行为")
        if event.event == "click" and row["exposure"] is None:
            raise HTTPException(409, "点击前需要先回传曝光")
        if row[event.event] is not None:
            return {"recorded": False}
        statement = (
            "UPDATE requests SET exposure=? WHERE request_id=?"
            if event.event == "exposure"
            else "UPDATE requests SET click=? WHERE request_id=?"
        )
        conn.execute(statement, (time.time(), event.request_id))
    Metrics(row["appkey"], "experiment", job=f"V{row['version']}").counter("live." + event.event)
    return {"recorded": True}


def summarize(rows):
    latencies = sorted(row["latency"] for row in rows if row["status"] == 200)
    exposures = sum(row["exposure"] is not None for row in rows)
    clicks = sum(row["click"] is not None for row in rows)

    def percentile(fraction):
        return round(latencies[math.ceil(len(latencies) * fraction) - 1], 2) if latencies else None

    return {
        "requests": len(rows),
        "failures": len(rows) - len(latencies),
        "users": len({row["user"] for row in rows}),
        "p50": percentile(0.5),
        "p95": percentile(0.95),
        "p99": percentile(0.99),
        "exposures": exposures,
        "clicks": clicks,
        "ctr": clicks / exposures if exposures else None,
    }


@router.get("/traffic")
def traffic(seconds: int = 300, source: Source = "all"):
    if seconds not in WINDOWS:
        raise HTTPException(422, "请选择 1、5、15 或 60 分钟")
    end = time.time()
    start = end - seconds
    width = seconds // 60
    with database("traffic") as conn:
        rows = conn.execute(
            """SELECT * FROM requests WHERE created>=? AND created<?
                             AND (?='all' OR source=?) ORDER BY created DESC""",
            (start, end, source, source),
        ).fetchall()
    buckets = [[] for index in range(60)]
    versions = defaultdict(list)
    totals = defaultdict(int)
    for row in rows:
        buckets[min(59, int((row["created"] - start) / width))].append(row)
        if row["route"] is not None:
            versions[row["route"], row["version"]].append(row)
            totals[row["route"]] += 1
    breakdown = []
    for (route, version), group in versions.items():
        breakdown.append(
            {
                "route": route,
                "version": version,
                "target": group[0]["target"],
                "share": len(group) / totals[route],
                **summarize(group),
            }
        )
    series = []
    for index, group in enumerate(buckets):
        metrics = summarize(group)
        series.append(
            {
                "time": start + width * index,
                "qps": len(group) / width,
                "errors": metrics["failures"] / width,
                "p95": metrics["p95"],
            }
        )
    return {
        "seconds": seconds,
        "source": source,
        "end": end,
        "summary": summarize(rows),
        "demo": sum(row["source"] == "demo" for row in rows),
        "series": series,
        "versions": breakdown,
        "recent": [dict(row) for row in rows[:30]],
    }
