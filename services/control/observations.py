import json
import sqlite3
import time
from collections import deque
from contextlib import closing
from hashlib import sha256

import psutil
from fastapi import APIRouter, HTTPException, Query

from shared.storage import ROOT

router = APIRouter()


def directories():
    for pattern in ("jobs/*/train", "serve-v*", "imports/*", "native/*/train", "native/*/serve"):
        for directory in ROOT.glob(pattern):
            if (directory / "observation.json").is_file():
                key = sha256(str(directory.relative_to(ROOT)).encode()).hexdigest()[:20]
                yield key, directory


def metadata(key, directory):
    info = json.loads((directory / "observation.json").read_text())
    if info["status"] == "running" and not psutil.pid_exists(info["pid"]):
        info["status"] = "interrupted"
    lineage = directory / "lineage.json"
    if lineage.is_file():
        try:
            info["lineage"] = json.loads(lineage.read_text())
        except ValueError:
            pass
    return dict(info, id=key)


@router.get("/observations")
def observations():
    return sorted(
        [metadata(key, path) for key, path in directories()], key=lambda row: row["started"], reverse=True
    )


def training_points(directory):
    path = directory / "training.jsonl"
    if not path.is_file():
        return []
    points = deque(maxlen=10000)
    with path.open("rb") as stream:
        if path.stat().st_size > 8388608:
            stream.seek(-8388608, 2)
            stream.readline()
        for line in stream:
            if line.endswith(b"\n"):
                points.append(json.loads(line))
    return list(points)


@router.get("/observations/{key}")
def observation(key: str, seconds: int = Query(default=0, ge=0, le=86400)):
    directory = next((path for name, path in directories() if name == key), None)
    if directory is None:
        raise HTTPException(404, "指标记录不存在")
    info = metadata(key, directory)
    series = {}
    with closing(sqlite3.connect(directory / "observations.db")) as conn:
        first, last = conn.execute("SELECT min(stamp),max(stamp) FROM buckets").fetchone()
        if last is not None:
            end = int(time.time() * 1000) if info["mode"] == "serve" and info["status"] == "running" else last
            start = end - seconds * 1000 if seconds else first
            width = max(1, (end - start) // 100 + 1)
            for bucket, role, category, stage, metric, count, total, low, high in conn.execute(
                """
                SELECT (stamp-?)/? AS slot,role,category,stage,metric,
                    sum(samples),sum(total),min(low),max(high) FROM buckets
                WHERE stamp>=? GROUP BY slot,role,category,stage,metric ORDER BY slot""",
                (start, width, start),
            ):
                name = role, category, stage, metric
                item = series.setdefault(
                    name,
                    dict(
                        role=role,
                        category=category,
                        stage=stage,
                        metric=metric,
                        count=0,
                        total=0,
                        min=low,
                        max=high,
                        points=[],
                    ),
                )
                item["count"] += count
                item["total"] += total
                item["min"] = min(item["min"], low)
                item["max"] = max(item["max"], high)
                item["points"].append([start + bucket * width, total / count, count, high])
    for item in series.values():
        item["mean"] = item["total"] / item["count"]
    return {"info": info, "training": training_points(directory), "series": list(series.values())}
