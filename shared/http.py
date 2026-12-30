import requests
from fastapi import FastAPI, HTTPException

from shared import telemetry
from shared.settings import CONTROL


def call(url, payload=None):
    try:
        state = telemetry.context.get()
        headers = {"X-AppKey": state["appkey"]} if state else {}
        response = requests.request(
            "GET" if payload is None else "POST", url, json=payload, headers=headers, timeout=(3, 260)
        )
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
        return {
            "name": name,
            "instance": telemetry.instance(name),
            "idc": telemetry.IDC,
            "env": telemetry.ENV,
            "dropped": telemetry.dropped,
        }

    return app
