"""Nonblocking process-local exporter and ASGI request instrumentation."""

import atexit
import logging
import os
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from queue import Empty, Full, Queue

import requests

from shared.settings import PORTS

TRAIN, ONLINE = "recflow.train", "recflow.inference"
IDC = os.getenv("FLOW_IDC", "idc-a")
ENV = os.getenv("FLOW_ENV", "local")
ENDPOINT = os.getenv("FLOW_OBSERVABILITY", f"http://127.0.0.1:{PORTS['observability']}")
context = ContextVar("business", default=None)
pending = Queue(100000)
lock = threading.Lock()
worker = None
dropped = 0


def instance(name):
    return os.getenv("FLOW_INSTANCE") or name + "-01"


def export():
    global dropped
    with requests.Session() as client:
        while True:
            batch = [pending.get()]
            deadline = time.monotonic() + 0.25
            while len(batch) < 2000:
                try:
                    batch.append(pending.get(timeout=max(0, deadline - time.monotonic())))
                except Empty:
                    break
            try:
                response = client.post(ENDPOINT + "/v1/metrics/batch", json=batch, timeout=(0.5, 3))
                response.raise_for_status()
            except (requests.RequestException, ValueError) as error:
                dropped += len(batch)
                logging.warning("Telemetry dropped %d samples: %s", len(batch), error)
            finally:
                for _ in batch:
                    pending.task_done()


def flush(timeout=3):
    """Wait for outstanding sends, bounded even if the receiver is offline."""
    deadline = time.monotonic() + timeout
    while pending.unfinished_tasks:
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)
    return True


def emit(record):
    global worker, dropped
    if worker is None:
        with lock:
            if worker is None:
                worker = threading.Thread(target=export, daemon=True)
                worker.start()
                atexit.register(flush)
    try:
        pending.put_nowait(record)
    except Full:
        dropped += 1


class Metrics:
    def __init__(self, appkey, service, **tags):
        self.tags = dict(appkey=appkey, service=service, instance=instance(service), idc=IDC, env=ENV)
        self.tags.update(tags)

    def record(self, name, value, kind="gauge", **kwargs):
        emit(
            {
                **self.tags,
                "name": name,
                "value": value,
                "kind": kind,
                "stamp": time.time_ns() // 1000,
                **kwargs,
            }
        )

    def gauge(self, name, value, **kwargs):
        self.record(name, value, **kwargs)

    def counter(self, name, value=1, **kwargs):
        self.record(name, value, "counter", **kwargs)

    def histogram(self, name, value, **kwargs):
        self.record(name, value, "histogram", **kwargs)

    @contextmanager
    def timer(self, name):
        start = time.perf_counter()
        try:
            yield
        finally:
            self.histogram(name, (time.perf_counter() - start) * 1000, unit="ms")


class Quality:
    def __init__(self, app, name):
        self.app, self.name = app, name

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (
            scope["type"] != "http"
            or path == "/health"
            or path.startswith(("/static/", "/observe/", "/resolve/"))
        ):
            return await self.app(scope, receive, send)
        key = dict(scope["headers"]).get(b"x-appkey", b"").decode("latin1")
        if key and key not in (TRAIN, ONLINE):
            from fastapi.responses import JSONResponse
            from starlette.concurrency import run_in_threadpool

            from shared.catalog import applications

            if key not in {a["appkey"] for a in await run_in_threadpool(applications)}:
                return await JSONResponse({"detail": "未注册的 AppKey"}, 422)(scope, receive, send)
        offline = path.startswith("/manage/") or path in ("/train", "/save", "/replay", "/select")
        state = {"explicit": bool(key), "appkey": key or (TRAIN if offline else ONLINE)}
        token = context.set(state)
        status = 500
        start = time.perf_counter()

        async def capture(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, capture)
        finally:
            context.reset(token)
            route = getattr(scope.get("route"), "path", None)
            if (
                route
                and scope["method"] != "GET"
                and not path.startswith("/dr/")
                and not (path == "/score" and b"x-flow-drill" in dict(scope["headers"]))
                and not path.startswith(("/register/", "/services/", "/applications", "/sources/"))
                and not (path.startswith("/flows/") and scope["method"] == "PUT")
            ):
                Metrics(state["appkey"], self.name).record(
                    scope["method"] + " " + route,
                    (time.perf_counter() - start) * 1000,
                    "request",
                    status=status,
                    unit="ms",
                )


def native_fields(event):
    category = str(event["table_name"])[:96]
    parts = str(event["unique_id"]).split("|")
    stage = parts[-1] if "flame" in category else parts[0]
    name = str(event["metric_name"])[:96]
    unit = next((u for u in ("us", "ms", "bytes", "ns") if name.endswith("_" + u)), "")
    labels = [str(event.get("source", ""))[:64], category, "" if stage.isdecimal() else stage[:128], name]
    return dict(
        name=".".join(x for x in labels if x),
        value=float(event["metric_value"]),
        stamp=int(event["timestamp_us"]),
        kind="histogram" if unit else "gauge",
        unit=unit,
    )
