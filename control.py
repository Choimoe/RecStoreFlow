import json
import os
import time
from pathlib import Path
from typing import Literal

import requests
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from common import PORTS, call, database, invoke, service
from native_schema import TrainingOptions
from observations import router

import applications
import telemetry

app = service("control")
app.include_router(router)
app.include_router(applications.router)
ACTIONS = {"training": {"train"}, "inference": {"restore", "check"}, "parameter": {"train", "restore", "check"},
           "archive": {"save", "load"}, "experiment": {"route", "replay", "select"}}
WEB = Path(__file__).with_name("web")
NATIVE = os.getenv("FLOW_NATIVE") == "1"
app.mount("/static", StaticFiles(directory=WEB), name="static")
DEFAULTS = {"backup": ["training.train", "archive.save"],
            "publish": ["archive.load", "inference.restore", "inference.check", "experiment.route"],
            "evaluate": ["experiment.replay"]}

with database("control") as conn:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS services(name TEXT PRIMARY KEY, address TEXT, enabled INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS replicas(name TEXT, instance TEXT, idc TEXT, env TEXT,
            address TEXT UNIQUE, enabled INTEGER DEFAULT 1, PRIMARY KEY(name, instance));
        CREATE TABLE IF NOT EXISTS flows(name TEXT, revision INTEGER, steps TEXT, PRIMARY KEY(name, revision));
        CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, name TEXT, revision INTEGER,
            started REAL, status TEXT, trace TEXT);
    """)
    if "params" not in {row["name"] for row in conn.execute("PRAGMA table_info(flows)")}:
        conn.execute("ALTER TABLE flows ADD COLUMN params TEXT DEFAULT '{}'")
    if "appkey" not in {row["name"] for row in conn.execute("PRAGMA table_info(runs)")}:
        conn.execute("ALTER TABLE runs ADD COLUMN appkey TEXT")
    conn.execute("UPDATE runs SET status='interrupted' WHERE status='running'")
    for name, steps in DEFAULTS.items():
        conn.execute("INSERT OR IGNORE INTO flows(name,revision,steps) VALUES (?,1,?)", (name, json.dumps(steps)))


@app.get("/", include_in_schema=False)
def console():
    return FileResponse(WEB / "index.html")


@app.get("/platform")
def platform():
    return {"native": NATIVE, "actions": ACTIONS}


@app.get("/inspect/{resource}")
def inspect(resource: str):
    sources = {"versions": "archive", "instances": "gateway", "routes": "experiment", "metrics": "experiment"}
    management = {"configs":"configuration", "datasets":"dataset", "jobs":"training"}
    if resource in management:
        return call(resolve(management[resource])["address"]+"/"+resource)
    if resource not in sources:
        raise HTTPException(404, "Unknown resource")
    if resource == "instances" and not NATIVE:
        return []
    return call(f"http://127.0.0.1:{PORTS[sources[resource]]}/{resource}")


@app.post("/predict")
def predict(inputs: dict):
    return invoke("experiment", "predict", inputs)


@app.get("/traffic")
def traffic(seconds: int = 300, source: Literal["all", "live", "demo"] = "all"):
    return call(f"http://127.0.0.1:{PORTS['experiment']}/traffic?seconds={seconds}&source={source}")


@app.post("/events")
def feedback(inputs: dict):
    return invoke("experiment", "events", inputs)


@app.post("/sample")
def sample():
    return invoke("experiment", "sample", {})


@app.delete("/instances/{version}")
def unload(version: int):
    try:
        response = requests.delete(f"http://127.0.0.1:{PORTS['gateway']}/instances/{version}", timeout=75)
    except requests.RequestException as error:
        raise HTTPException(503, str(error)) from error
    if not response.ok:
        raise HTTPException(response.status_code, response.text[:300])
    return response.json()


@app.post("/register/{name}")
def register(name: str, port: int | None = None):
    if name not in PORTS or name == "control":
        raise HTTPException(404, "Unknown service")
    if port is not None and not 1024 <= port <= 65535:
        raise HTTPException(422, "Invalid local port")
    address = f"http://127.0.0.1:{port or PORTS[name]}"
    try:
        info = requests.get(address + "/health", timeout=1).json()
        if info["name"] != name or not all(isinstance(info[k], str) for k in ("idc","env","instance")):
            raise ValueError()
    except (requests.RequestException, ValueError, TypeError, KeyError):
        raise HTTPException(409, "无法确认实例身份")
    with database("control") as conn:
        conn.execute("INSERT OR IGNORE INTO services VALUES (?,?,1)", (name, address))
        conn.execute("INSERT OR REPLACE INTO replicas VALUES (?,?,?,?,?,1)",
                     (name, info["instance"], info["idc"], info["env"], address))
    return {**info, "address": address}


@app.get("/services")
def services():
    with database("control") as conn:
        rows = [dict(row) for row in conn.execute("SELECT * FROM services")]
        replicas = [dict(row) for row in conn.execute("SELECT * FROM replicas ORDER BY rowid")]
    for row in rows:
        row["instances"] = [r for r in replicas if r["name"] == row["name"]]
        for r in row["instances"]:
            try:
                info = requests.get(r["address"] + "/health", timeout=1).json()
                r["healthy"] = info["name"] == row["name"] and info["instance"] == r["instance"]
                r["dropped"] = info.get("dropped", 0)
            except (requests.RequestException, ValueError, KeyError, TypeError):
                r["healthy"] = False
        row["healthy"] = any(r["enabled"] and r["healthy"] for r in row["instances"])
    return rows


@app.put("/services/{name}/{instance}")
def toggle_replica(name: str, instance: str, enabled: bool):
    with database("control") as conn:
        if not conn.execute("UPDATE replicas SET enabled=? WHERE name=? AND instance=?",
                            (enabled, name, instance)).rowcount:
            raise HTTPException(404, "Unknown instance")
    return {"enabled": enabled}


@app.put("/services/{name}")
def toggle(name: str, enabled: bool):
    with database("control") as conn:
        if not conn.execute("UPDATE services SET enabled=? WHERE name=?", (enabled, name)).rowcount:
            raise HTTPException(404, "Unknown service")
    return {"enabled": enabled}


@app.get("/resolve/{name}")
def resolve(name: str, idc: str | None = None):
    with database("control") as conn:
        row = conn.execute("SELECT r.address FROM replicas r JOIN services s ON r.name=s.name WHERE r.name=? AND s.enabled=1 AND r.enabled=1 AND (? IS NULL OR (r.idc=? AND r.env=?)) ORDER BY r.address=s.address DESC,r.rowid", (name,idc,idc,telemetry.ENV)).fetchone()
    if not row:
        raise HTTPException(503, f"服务 {name} 未注册或已下线，请在微服务管理中检查状态")
    return dict(row)


class Parameters(TrainingOptions, extra="forbid"):
    config_id: int | None = Field(default=None, ge=1)
    dataset_id: int | None = Field(default=None, ge=1)
    version: int | None = Field(default=None, ge=1)
    percent: int | None = Field(default=None, ge=1, le=100)


class Definition(BaseModel):
    steps: list[str] = Field(min_length=1, max_length=16)
    params: Parameters = Field(default_factory=Parameters)


@app.put("/flows/{name}")
def deploy(name: str, definition: Definition):
    if len(name) > 48 or not name.replace("-", "").replace("_", "").isalnum():
        raise HTTPException(422, "使用中文、字母、数字、下划线或短横线，最多 48 字符")
    for step in definition.steps:
        target, _, action = step.partition(".")
        if action not in ACTIONS.get(target, set()):
            raise HTTPException(422, f"Invalid action: {step}")
    with database("control") as conn:
        conn.execute("BEGIN IMMEDIATE")
        revision = conn.execute("SELECT coalesce(max(revision),0)+1 FROM flows WHERE name=?", (name,)).fetchone()[0]
        conn.execute("INSERT INTO flows(name,revision,steps,params) VALUES (?,?,?,?)",
                     (name, revision, json.dumps(definition.steps), definition.params.model_dump_json(exclude_unset=True, exclude_none=True)))
    return {"name": name, "revision": revision}


@app.get("/flows")
def flows():
    with database("control") as conn:
        return [dict(row) | {"steps": json.loads(row["steps"]), "params": json.loads(row["params"])}
                for row in conn.execute("SELECT * FROM flows ORDER BY revision DESC, rowid DESC")]


@app.get("/runs")
def runs():
    with database("control") as conn:
        return [dict(row) | {"trace": json.loads(row["trace"])}
                for row in conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 50")]


@app.post("/flows/{name}/run")
def run(name: str, inputs: dict, revision: int | None = None):
    with database("control") as conn:
        flow = conn.execute("""SELECT * FROM flows WHERE name=? AND (? IS NULL OR revision=?)
                              ORDER BY revision DESC LIMIT 1""", (name, revision, revision)).fetchone()
        if not flow:
            raise HTTPException(404, "Unknown flow")
        steps = json.loads(flow["steps"])
        if not telemetry.context.get().get("explicit"):
            telemetry.context.get()["appkey"] = (telemetry.TRAIN if any(
                step in ("training.train","parameter.train", "archive.save", "experiment.replay") for step in steps
            ) else telemetry.ONLINE)
        run_id = conn.execute("INSERT INTO runs(name,revision,started,status,trace,appkey) VALUES (?,?,?,'running','[]',?)",
                              (name, flow["revision"], time.time(), telemetry.context.get()["appkey"])).lastrowid
    inputs = json.loads(flow["params"]) | inputs
    trace = []
    status = "failed"
    try:
        for step in steps:
            target, action = step.split(".")
            started = time.monotonic()
            trace.append({"step": step, "ok": None, "started": time.time()})
            with database("control") as conn:
                conn.execute("UPDATE runs SET trace=? WHERE id=?", (json.dumps(trace), run_id))
            result = invoke(target, action, inputs)
            inputs.update(result)
            trace[-1].update(ok=True, seconds=time.monotonic() - started,
                             output={key: value for key, value in result.items() if key != "weights"})
        status = "completed"
    except HTTPException as error:
        trace[-1].update(ok=False, error=error.detail, seconds=time.monotonic() - started)
        raise
    finally:
        with database("control") as conn:
            conn.execute("UPDATE runs SET status=?,trace=? WHERE id=?", (status, json.dumps(trace), run_id))
    inputs.pop("weights", None)
    return {"run": run_id, "revision": flow["revision"], "result": inputs}


@app.get("/observe/{resource:path}")
def observe(resource: str, request: Request):
    if resource not in {"healthz", "v1/dimensions", "v1/quality", "v1/metrics/catalog", "v1/metrics/query"}:
        raise HTTPException(404, "Unknown observability resource")
    try:
        response = requests.get(f"{telemetry.ENDPOINT}/{resource}", params=request.query_params, timeout=10)
        return JSONResponse(response.json(), status_code=response.status_code)
    except (requests.RequestException, ValueError):
        raise HTTPException(503, "观测服务不可用")


@app.get("/dr/report")
@app.post("/dr/{action}")
def gateway(request: Request, action: str = "report", body: dict | None = None):
    if (request.method,action) not in {("GET","report"),("POST","policy"),("POST","fault"),("POST","request")}:
        raise HTTPException(404, "Unknown gateway resource")
    address = resolve("gateway")["address"]
    try:
        result = requests.request(request.method, address+"/dr/"+action, params=request.query_params,
                                  headers={"X-AppKey": telemetry.context.get()["appkey"]},
                                  json=body, timeout=(1, 18))
        return JSONResponse(result.json(), status_code=result.status_code)
    except (requests.RequestException, ValueError):
        raise HTTPException(503, "流量网关不可用")


@app.post("/manage/{action}")
def manage(action: str, body: dict):
    target = {"configs":"configuration", "rollback":"configuration",
              "datasets":"dataset", "read":"dataset", "preview":"dataset"}.get(action)
    if not target:
        raise HTTPException(404,"Unknown management action")
    return invoke(target,action,body)
