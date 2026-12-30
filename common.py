import fcntl
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import telemetry
import requests
from fastapi import FastAPI, HTTPException

ROOT = Path(os.getenv("FLOW_DATA", "data"))
ROOT.mkdir(parents=True, exist_ok=True)
PORTS = {"control": 8710, "parameter": 8711, "archive": 8712, "experiment": 8713, "observability": 8714, "gateway": 8715,
         "training": 8716, "inference": 8717, "configuration": 8718, "dataset": 8719}
CONTROL = "http://127.0.0.1:8710"


@contextmanager
def route_lock():
    with (ROOT / "route.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def database(name):
    conn = sqlite3.connect(ROOT / f"{name}.db", timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def call(url, payload=None):
    try:
        state = telemetry.context.get()
        headers = {"X-AppKey": state["appkey"]} if state else {}
        response = requests.request("GET" if payload is None else "POST", url,
                                    json=payload, headers=headers, timeout=(3, 260))
        if not response.ok:
            try:
                detail = response.json()["detail"]
            except (KeyError, TypeError, ValueError):
                detail = response.text[:300]
            raise HTTPException(response.status_code, detail)
        return response.json()
    except requests.RequestException as error:
        raise HTTPException(503, str(error)) from error


def invoke(service, action, payload):
    if service == "parameter" and action == "train":
        service = "training"
    if service in ("parameter", "inference") and action in ("restore", "check"):
        service = "gateway"
    address = call(f"{CONTROL}/resolve/{service}")["address"]
    return call(f"{address}/{action}", payload)


def service(name, lifespan=None):
    app = FastAPI(title=f"RecStoreFlow · {name}", lifespan=lifespan)
    if name != "observability":
        app.add_middleware(telemetry.Quality, name=name)

    @app.get("/health")
    def health():
        return {"name": name, "instance": telemetry.instance(name), "idc": telemetry.IDC, "env": telemetry.ENV, "dropped": telemetry.dropped}

    return app
