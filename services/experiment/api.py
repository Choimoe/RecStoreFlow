import math
import random
import time

from fastapi import HTTPException
from pydantic import BaseModel, Field

from shared.http import invoke, service
from shared.routing import choose
from shared.storage import database, route_lock

from .traffic import record, router

app = service("experiment")
app.include_router(router)
with database("experiment") as conn:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS routes(id INTEGER PRIMARY KEY, baseline INTEGER, candidate INTEGER, percent INTEGER);
        CREATE TABLE IF NOT EXISTS metrics(route INTEGER, version INTEGER, samples INTEGER, logloss REAL);
    """)


class Route(BaseModel):
    version: int
    percent: int = Field(default=100, ge=1, le=100)


@app.get("/current")
def current():
    with database("experiment") as conn:
        row = conn.execute("SELECT * FROM routes ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        raise HTTPException(409, "Publish baseline first")
    return dict(row)


@app.get("/active")
def active():
    with database("experiment") as conn:
        row = conn.execute("SELECT baseline,candidate FROM routes ORDER BY id DESC LIMIT 1").fetchone()
    return {"versions": [version for version in row if version] if row else []}


@app.get("/routes")
def routes():
    with database("experiment") as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM routes ORDER BY id DESC LIMIT 100")]


@app.post("/route")
def route(change: Route):
    with route_lock():
        return switch(change)


def switch(change):
    invoke("inference", "check", {"version": change.version})
    baseline = change.version
    candidate = None
    if change.percent < 100:
        baseline = current()["baseline"]
        if baseline == change.version:
            raise HTTPException(409, "Choose a different candidate")
        invoke("inference", "check", {"version": baseline})
        candidate = change.version
    with database("experiment") as conn:
        conn.execute(
            "INSERT INTO routes(baseline,candidate,percent) VALUES (?,?,?)",
            (baseline, candidate, change.percent),
        )
    return {"route": current()}


class Request(BaseModel):
    origin: str | None = Field(default=None, pattern=r"^idc-[abc]$")
    user: int = Field(ge=0, lt=64)
    item: int = Field(ge=0, lt=64)


@app.post("/predict")
def predict(request: Request):
    return inference(request, "live")


@app.post("/sample")
def sample():
    return inference(Request(user=random.randrange(64), item=random.randrange(64)), "demo")


def inference(request, source):
    started = time.perf_counter()
    route = {}
    version = probability = None
    status = 500
    try:
        route = current()
        version = choose(route, request.user)
        result = invoke(
            "gateway",
            "score",
            {
                "version": version,
                "origin": request.origin,
                "source": source,
                "pairs": [[request.user, request.item]],
            },
        )
        probability = result["scores"][0]
        status = 200
    except HTTPException as error:
        status = error.status_code
        raise
    finally:
        latency = round((time.perf_counter() - started) * 1000, 3)
        token = record(
            request,
            source,
            route,
            version,
            status,
            latency,
            probability,
            request.user % 4 == request.item % 4,
        )
    return {
        "request_id": token,
        "route": route["id"],
        "version": version,
        "probability": probability,
        "latency_ms": latency,
        "routing": result["routing"],
    }


@app.post("/replay")
def replay():
    config = current()
    groups = {}
    rng = random.Random(2026)
    for sample in range(2048):
        user, item = rng.randrange(64), rng.randrange(64)
        groups.setdefault(choose(config, user), []).append([user, item])
    metrics = []
    for version, pairs in groups.items():
        scores = invoke("inference", "score", {"version": version, "pairs": pairs})["scores"]
        loss = sum(
            -math.log(max(1e-9, score if user % 4 == item % 4 else 1 - score))
            for (user, item), score in zip(pairs, scores, strict=True)
        ) / len(pairs)
        metrics.append({"route": config["id"], "version": version, "samples": len(pairs), "logloss": loss})
    with database("experiment") as conn:
        conn.executemany("INSERT INTO metrics VALUES (:route,:version,:samples,:logloss)", metrics)
    return {"metrics": metrics}


@app.get("/metrics")
def history():
    with database("experiment") as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM metrics ORDER BY rowid DESC LIMIT 100")]


@app.post("/select")
def select():
    with route_lock():
        config = current()
        if not config["candidate"]:
            raise HTTPException(409, "需要先部署两个分流版本")
        metrics = replay()["metrics"]
        losses = {row["version"]: row["logloss"] for row in metrics}
        if len(losses) != 2:
            raise HTTPException(409, "两组均须有回放样本，请调整流量比例")
        baseline, candidate = config["baseline"], config["candidate"]
        winner = candidate if losses[candidate] < losses[baseline] else baseline
        return switch(Route(version=winner)) | {"metrics": metrics, "winner": winner}
