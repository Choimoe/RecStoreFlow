import os
from typing import Literal

import requests
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from shared import telemetry
from shared.http import call, invoke, service
from shared.settings import PORTS, PROJECT

from . import applications, k8s, observations, registry, workflows

app = service("control")
for module in (applications, registry, workflows, observations, k8s):
    app.include_router(module.router)
WEB = PROJECT / "web"
NATIVE = os.getenv("FLOW_NATIVE") == "1"
app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/", include_in_schema=False)
def console():
    return FileResponse(WEB / "index.html")


@app.get("/platform")
def platform():
    return {"native": NATIVE, "actions": workflows.ACTIONS}


@app.get("/inspect/{resource}")
def inspect(resource: str):
    sources = {"versions": "archive", "instances": "gateway", "routes": "experiment", "metrics": "experiment"}
    management = {"configs": "configuration", "datasets": "dataset", "jobs": "training"}
    if resource in management:
        return call(registry.resolve(management[resource])["address"] + "/" + resource)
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
    if (request.method, action) not in {
        ("GET", "report"),
        ("POST", "policy"),
        ("POST", "fault"),
        ("POST", "request"),
    }:
        raise HTTPException(404, "Unknown gateway resource")
    address = registry.resolve("gateway")["address"]
    try:
        result = requests.request(
            request.method,
            address + "/dr/" + action,
            params=request.query_params,
            headers={"X-AppKey": telemetry.context.get()["appkey"]},
            json=body,
            timeout=(1, 18),
        )
        return JSONResponse(result.json(), status_code=result.status_code)
    except (requests.RequestException, ValueError):
        raise HTTPException(503, "流量网关不可用")


@app.post("/manage/{action}")
def manage(action: str, body: dict):
    target = {
        "configs": "configuration",
        "rollback": "configuration",
        "datasets": "dataset",
        "read": "dataset",
        "preview": "dataset",
    }.get(action)
    if not target:
        raise HTTPException(404, "Unknown management action")
    return invoke(target, action, body)
