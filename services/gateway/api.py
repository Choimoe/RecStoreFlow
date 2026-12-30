"""Version-pinned inference routing across local, independent PS processes."""

import logging
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Literal

import requests
from fastapi import HTTPException, Query
from pydantic import BaseModel, Field

from shared import telemetry
from shared.catalog import inference_instances
from shared.http import call, service
from shared.routing import choose
from shared.settings import PORTS

from . import journal
from .journal import DEFAULT, ZONES

lock = threading.RLock()
probe_lock = threading.Lock()
policies = journal.policies()
nodes = {}
faults = {}
recovering = {}
breakers = {}
outages = {}
RAMP = 20
BUDGET = 1.5


def registry():
    return [r for r in inference_instances(telemetry.ENV) if r["idc"] in ZONES]


def probe(row):
    row.update(healthy=False, models=[])
    try:
        info = requests.get(row["address"] + "/health", timeout=0.6).json()
        if info["name"] != "inference" or any(info[k] != row[k] for k in ("instance", "env", "idc")):
            return row
        result = requests.get(row["address"] + "/instances", timeout=0.8)
        result.raise_for_status()
        row.update(models=[m for m in result.json() if m["healthy"]], healthy=True)
    except (requests.RequestException, ValueError, KeyError, TypeError):
        pass
    return row


def transition(appkey, target, now, rule):
    recovering[appkey, target] = now
    journal.event(appkey, "drill", f"{target} 演练持续 {now - rule['started']:.1f} 秒，{RAMP} 秒内恢复权重")


def refresh():
    with probe_lock, ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(probe, registry()))
        now = time.time()
        with lock:
            for r in rows:
                name = r["instance"]
                old = nodes.get(name)
                if old and (old["healthy"], old["enabled"]) != (r["healthy"], r["enabled"]):
                    up = r["healthy"] and r["enabled"]
                    if up:
                        elapsed = now - outages.pop(name, now)
                        journal.event("*", "all", f"{name} 恢复，探测不可用时长 {elapsed:.1f} 秒，开始回切")
                        recovering["*", name] = now
                    else:
                        outages.setdefault(name, now)
                        journal.event("*", "all", name + " 不可用或被摘除")
                if old and old["healthy"] and r["healthy"]:
                    before = {m["version"] for m in old["models"]}
                    after = {m["version"] for m in r["models"]}
                    if before != after:
                        journal.event(
                            "*",
                            "all",
                            name + " 可用版本 " + (", ".join(f"V{v}" for v in sorted(after)) or "无"),
                        )
            nodes.clear()
            nodes.update((r["instance"], r) for r in rows)
            for key, rule in list(faults.items()):
                if now >= rule["expires"]:
                    del faults[key]
                    transition(*key, now, rule)
            for key, start in list(recovering.items()):
                if now >= start + RAMP:
                    del recovering[key]
                    journal.event(key[0], "all" if key[0] == "*" else "drill", key[1] + " 回切完成")
            for key, until in list(breakers.items()):
                if until <= now:
                    del breakers[key]


def heartbeat(stop):
    while not stop.wait(2):
        try:
            refresh()
        except Exception:
            logging.exception("Replica probe failed")


@asynccontextmanager
async def lifespan(app):
    refresh()
    stop = threading.Event()
    thread = threading.Thread(target=heartbeat, args=(stop,), daemon=True)
    thread.start()
    yield
    stop.set()
    thread.join(3)


app = service("gateway", lifespan)


def appkey():
    return telemetry.context.get()["appkey"]


def headers(drill=False):
    return {"X-AppKey": appkey(), **({"X-Flow-Drill": "1"} if drill else {})}


def fanout(action, body):
    targets = [r for r in registry() if r["enabled"]]
    if body.get("inference_queue"):
        from shared.scheduler import SITES

        names = {site + "-recstore-inference": v[1] for site, v in SITES.items()}
        if not isinstance(body["inference_queue"], str) or body["inference_queue"] not in names:
            raise HTTPException(422, "推理队列不存在")
        targets = [r for r in targets if r["idc"] == names[body["inference_queue"]]]
    if not targets:
        raise HTTPException(503, "没有启用的推理服务")
    hdr = headers()
    errors = {}

    def send(row):
        try:
            response = requests.post(row["address"] + "/" + action, json=body, headers=hdr, timeout=(1, 90))
            if response.ok:
                return row["instance"]
            errors[row["instance"]] = (response.status_code, response.json().get("detail", "副本请求失败"))
        except (requests.RequestException, ValueError):
            pass
        return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        done = list(filter(None, pool.map(send, targets)))
    refresh()
    if not done:
        if errors and action == "restore":
            raise HTTPException(*next(iter(errors.values())))
        raise HTTPException(503, "所有副本均未完成 " + action)
    return done


@app.post("/restore")
def restore(body: dict):
    done = fanout("restore", body)
    return {"restored": body["version"], "replicas": done}


@app.post("/check")
def check(body: dict):
    done = fanout("check", {"version": body["version"]})
    return {"checked": body["version"], "ready": done}


@app.get("/instances")
def instances():
    with lock:
        return [dict(m, instance=r["instance"], idc=r["idc"]) for r in nodes.values() for m in r["models"]]


@app.delete("/instances/{version}")
def unload(version: int):
    failed = []
    for r in registry():
        try:
            response = requests.delete(r["address"] + f"/instances/{version}", timeout=20)
            if response.status_code == 409:
                raise HTTPException(409, "无法释放在线版本")
            response.raise_for_status()
        except requests.RequestException:
            failed.append(r["instance"])
    refresh()
    if failed:
        raise HTTPException(503, "部分实例释放失败 " + ", ".join(failed))
    return {"unloaded": version}


class Policy(BaseModel):
    scope: Literal["live", "drill"]
    weights: dict[str, int] = Field(max_length=3)


@app.post("/dr/policy")
def policy(body: Policy):
    key = appkey()
    if set(body.weights) != set(ZONES) or min(body.weights.values()) < 0 or sum(body.weights.values()) != 100:
        raise HTTPException(422, "请给三个机房分配非负权重，总和为 100")
    with lock:
        journal.event(key, body.scope, "机房权重 " + str(body.weights), body.weights)
        policies[key, body.scope] = body.weights
    return body


class Fault(BaseModel):
    target: str
    mode: Literal["down", "delay", "error", "recover", "reset"]
    delay_ms: int = Field(default=100, ge=1, le=2000)
    percent: int = Field(default=10, ge=1, le=100)
    duration: int = Field(default=120, ge=5, le=900)


@app.post("/dr/fault")
def fault(body: Fault):
    key, now = appkey(), time.time()
    target = body.target
    with lock:
        if body.mode == "reset":
            for table in (faults, recovering):
                for entry in list(table):
                    if entry[0] == key:
                        del table[entry]
            journal.event(key, "drill", "结束演练，清除注入与回切限制")
            return {"reset": True}
        if target not in ZONES and target not in nodes:
            raise HTTPException(404, "未知机房或实例")
        if body.mode == "recover":
            rule = faults.pop((key, target), None)
            if rule:
                transition(key, target, now, rule)
            return {"recovering": True}
        rule = dict(body.model_dump(), started=now, expires=now + body.duration)
        faults[key, target] = rule
        recovering.pop((key, target), None)
        label = {"down": "模拟宕机", "delay": f"延迟 {body.delay_ms} ms", "error": f"失败率 {body.percent}%"}
        journal.event(key, "drill", f"{target} {label[body.mode]} · {body.duration} 秒")
        return rule


def state(key, drill, now):
    with lock:
        weights = policies.get((key, "drill" if drill else "live"), DEFAULT)
        targets = []
        for name, r in nodes.items():
            zone = r["idc"]
            rules = [
                faults[key, t]
                for t in (zone, name)
                if drill and (key, t) in faults and faults[key, t]["expires"] > now
            ]
            starts = [recovering.get(("*", name), 0)]
            if drill:
                starts.extend(recovering.get((key, t), 0) for t in (name, zone))
            factor = min(1, max(0, (now - max(starts)) / RAMP))
            available = bool(
                r["enabled"]
                and r["healthy"]
                and weights[zone]
                and not any(f["mode"] == "down" for f in rules)
            )
            versions = [m["version"] for m in r["models"] if breakers.get((name, m["version"]), 0) <= now]
            targets.append(dict(r, available=available, versions=versions, rules=rules, factor=factor))
    return weights, targets


def order(targets, weights, version, origin):
    groups = {z: [] for z in ZONES}
    for r in targets:
        if r["available"] and version in r["versions"]:
            groups[r["idc"]].append(r)
    remaining = [z for z in ZONES if groups[z]]
    # Locality first. While recovering, gradually re-admit local requests.
    while remaining:
        if origin in remaining and random.random() < max(r["factor"] for r in groups[origin]):
            zone = origin
        else:
            choices = [z for z in remaining if z != origin] or remaining
            zone = random.choices(
                choices, [weights[z] * max(0.01, max(r["factor"] for r in groups[z])) for z in choices]
            )[0]
        remaining.remove(zone)
        pool = groups[zone]
        while pool:
            row = random.choices(pool, [max(0.01, r["factor"]) for r in pool])[0]
            pool.remove(row)
            yield row


class Batch(BaseModel):
    version: int = Field(gt=0)
    origin: Literal["idc-a", "idc-b", "idc-c"] | None = None
    source: Literal["live", "demo"] = "live"
    pairs: list[tuple[int, int]] = Field(min_length=1, max_length=4096)


def attempt(row, batch, drill):
    for rule in row["rules"]:
        if rule["mode"] == "delay":
            time.sleep(min(BUDGET, rule["delay_ms"] / 1000))
            if rule["delay_ms"] >= BUDGET * 1000:
                return 504, None, "模拟超时"
        if rule["mode"] == "error" and random.randrange(100) < rule["percent"]:
            return 503, None, "模拟失败"
    try:
        response = requests.post(
            row["address"] + "/score",
            json={"version": batch.version, "pairs": batch.pairs},
            headers=headers(drill),
            timeout=(0.4, BUDGET),
        )
        if response.ok:
            return 200, response.json()["scores"], ""
        return response.status_code, None, "HTTP " + str(response.status_code)
    except requests.Timeout:
        return 504, None, "超时"
    except (requests.RequestException, ValueError, KeyError):
        return 503, None, "连接或响应异常"


def dispatch(batch, drill=False):
    start = time.perf_counter()
    key = appkey()
    weights, targets = state(key, drill, time.time())
    origin = batch.origin or random.choices(ZONES, [weights[z] for z in ZONES])[0]
    attempts = []
    status = 503
    try:
        for row in order(targets, weights, batch.version, origin):
            tick = time.perf_counter()
            status, scores, reason = attempt(row, batch, drill)
            attempts.append(
                dict(
                    idc=row["idc"],
                    instance=row["instance"],
                    status=status,
                    ms=round((time.perf_counter() - tick) * 1000, 3),
                    reason=reason,
                )
            )
            if status == 200:
                return dict(
                    scores=scores,
                    routing=dict(
                        origin=origin,
                        idc=row["idc"],
                        instance=row["instance"],
                        attempts=len(attempts),
                        version=batch.version,
                    ),
                )
            if status in (400, 422):
                break
            if not drill:
                with lock:
                    breakers[row["instance"], batch.version] = time.time() + 5
            if len(attempts) >= 3:
                break
        raise HTTPException(status, f"V{batch.version} 无可用推理副本或请求失败")
    finally:
        duration = (time.perf_counter() - start) * 1000
        source = "drill" if drill else batch.source
        journal.record(key, source, origin, batch.version, duration, status, attempts)
        metrics = telemetry.Metrics(key, "gateway", job=f"V{batch.version}", idc=origin)
        metrics.histogram(source + ".routing_ms", duration, unit="ms")
        metrics.counter(source + ".retries", max(0, len(attempts) - 1))
        metrics.counter(source + ".failed", int(status != 200))
        if status == 200:
            metrics.counter(source + ".to." + attempts[-1]["idc"])


@app.post("/score")
def score(batch: Batch):
    return dispatch(batch)


class Drill(BaseModel):
    origin: Literal["idc-a", "idc-b", "idc-c"] | None = None
    user: int | None = Field(default=None, ge=0, lt=64)


@app.post("/dr/request")
def drill(body: Drill):
    config = call(f"http://127.0.0.1:{PORTS['experiment']}/current")
    user = random.randrange(64) if body.user is None else body.user
    batch = Batch(version=choose(config, user), origin=body.origin, pairs=[(user, random.randrange(64))])
    return dispatch(batch, True)


@app.get("/dr/report")
def dashboard(
    source: Literal["live", "demo", "drill"] = "drill",
    seconds: int = Query(300, ge=10, le=86400),
    since: float = Query(0, ge=0),
    version: int = Query(0, ge=0),
):
    key = appkey()
    weights, targets = state(key, source == "drill", time.time())
    with lock:
        rules = [r for (k, t), r in faults.items() if k == key] if source == "drill" else []
    for target in targets:
        target.pop("models")
        target.pop("address")
    return dict(
        weights=weights,
        targets=targets,
        rules=rules,
        appkey=key,
        now=time.time(),
        **journal.report(key, source, seconds, since, version),
    )
