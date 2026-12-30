import argparse
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import requests
from fastapi import HTTPException

from shared import telemetry
from shared.http import call, invoke
from shared.settings import CONTROL, MINIO_PORT, PORTS, PROJECT


def local_clickhouse(children):
    directory = PROJECT / "data/ch"
    binary = directory / "clickhouse"
    if not binary.is_file():
        raise RuntimeError("Missing data/ch/clickhouse. See README for local ClickHouse setup.")
    config = Path(__file__).resolve().with_name("clickhouse-local.xml")
    endpoint = "http://127.0.0.1:18123"
    with (directory / "server.log").open("a") as log:
        process = subprocess.Popen(
            [binary, "server", "--config-file=" + str(config)],
            cwd=directory,
            env=dict(os.environ, CLICKHOUSE_WATCHDOG_ENABLE="0"),
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    children.append(process)
    for _ in range(100):
        if process.poll() is not None:
            break
        try:
            if requests.get(endpoint + "/ping", timeout=1).text.strip() == "Ok.":
                os.environ["FLOW_CLICKHOUSE"] = endpoint
                return process
        except requests.RequestException:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"Local ClickHouse startup failed: {directory}/server.log")


def minio(directory, children):
    if os.getenv("FLOW_S3_ENDPOINT"):
        if not os.getenv("FLOW_BUCKET"):
            raise RuntimeError("External MinIO requires FLOW_BUCKET and an existing bucket")
        return
    import boto3

    binary = shutil.which("minio")
    if not binary:
        raise RuntimeError("Activate the virtual environment with minio on PATH")
    endpoint = f"http://127.0.0.1:{MINIO_PORT}"
    user = "recstoreflow"
    password = secrets.token_urlsafe(32)
    directory.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, MINIO_ROOT_USER=user, MINIO_ROOT_PASSWORD=password, MINIO_BROWSER="off")
    with (directory / "minio.log").open("a") as log:
        process = subprocess.Popen(
            [binary, "server", directory / "objects", "--address", f"127.0.0.1:{MINIO_PORT}"],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    children.append(process)
    for attempt in range(100):
        if process.poll() is not None:
            raise RuntimeError(f"MinIO exited: {directory}/minio.log")
        try:
            if requests.get(endpoint + "/minio/health/ready", timeout=1).ok:
                break
        except requests.RequestException:
            pass
        time.sleep(0.2)
    else:
        raise RuntimeError("MinIO startup timeout")
    os.environ.update(
        FLOW_S3_ENDPOINT=endpoint,
        FLOW_BUCKET="recstoreflow",
        AWS_ACCESS_KEY_ID=user,
        AWS_SECRET_ACCESS_KEY=password,
        AWS_DEFAULT_REGION="us-east-1",
    )
    os.environ.pop("AWS_SESSION_TOKEN", None)
    store = boto3.client("s3", endpoint_url=endpoint)
    if not any(bucket["Name"] == "recstoreflow" for bucket in store.list_buckets()["Buckets"]):
        store.create_bucket(Bucket="recstoreflow")


def shutdown(signum, frame):
    raise KeyboardInterrupt


def service_module(name, native):
    backend = "api"
    if name in ("archive", "parameter", "inference"):
        backend = "native" if native else "local"
    return f"services.{name}.{backend}"


def topology(native):
    replicas = [
        (name, PORTS[name], None)
        for name in (
            "control",
            "observability",
            "configuration",
            "dataset",
            "parameter",
            "archive",
            "training",
            "experiment",
            "inference",
        )
    ]
    if native or os.getenv("FLOW_PS", "local") != "recstore":
        replicas += [
            (role, PORTS[role] + 10 * i, zone)
            for i, zone in enumerate(("b", "c"), 1)
            for role in ("parameter", "inference")
        ]
    replicas.append(("gateway", PORTS["gateway"], None))
    return replicas


def prepare_native(children):
    local = PROJECT / "data/perf"
    if "RECSTORE_ROOT" not in os.environ and (local / "source/recstore_config.json").is_file():
        os.environ["RECSTORE_ROOT"] = str(local / "source")
        os.environ.setdefault("RECSTORE_BUILD", str(local / "build"))
    if "RECSTORE_ROOT" not in os.environ:
        raise RuntimeError("Set RECSTORE_ROOT to a RecStore source checkout")
    source = Path(os.environ["RECSTORE_ROOT"]).resolve()
    build = Path(os.getenv("RECSTORE_BUILD", source / "build")).resolve()
    if not (build / "lib/libreport.so").is_file():
        print("Native reporter missing. For PS stage metrics build with -DUSE_PERF_REPORT=ON.", flush=True)
    for path in (source / "recstore_config.json", build / "bin/ps_server", build / "lib/lib_recstore_ops.so"):
        if not path.is_file():
            raise RuntimeError(f"Missing {path}")
    directory = Path(os.environ.setdefault("FLOW_DATA", "data/platform")).resolve()
    minio(directory, children)


def launch(name, port, zone, native, children):
    module = service_module(name, native)
    env = os.environ.copy()
    if name in ("parameter", "inference"):
        env.update(FLOW_IDC="idc-" + (zone or "a"), FLOW_INSTANCE=name + "-" + (zone or "01"))
    env["FLOW_NATIVE"] = "1" if native else "0"
    if name != "observability":
        for key in ("FLOW_CH_PASSWORD", "FLOW_CH_USER", "FLOW_CLICKHOUSE"):
            env.pop(key, None)
    if name not in ("archive", "dataset"):
        for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
            env.pop(key, None)
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", module + ":app", "--port", str(port), "--log-level", "warning"],
        env=env,
        start_new_session=True,
    )
    children.append(process)
    for attempt in range(200):
        if process.poll() is not None:
            raise RuntimeError(f"{name} exited")
        try:
            if requests.get(f"http://127.0.0.1:{port}/health", timeout=1).json()["name"] == name:
                break
        except requests.RequestException:
            pass
        time.sleep(0.1)
    else:
        raise RuntimeError(f"{name} startup timeout")
    if name != "control":
        call(f"{CONTROL}/register/{name}?port={port}", {})
    return process


def restore_active_versions():
    # FLOW_DATA is set during native setup, before importing storage.
    from shared.scheduler import recovery_plan

    for version in call(f"http://127.0.0.1:{PORTS['experiment']}/active")["versions"]:
        snapshot = invoke("archive", "load", {"version": version})
        restored = False
        for spec in recovery_plan(version) or [{}]:
            ctx = telemetry.context.set({"appkey": spec.pop("appkey", telemetry.ONLINE)})
            try:
                invoke("inference", "restore", dict(snapshot, version=version, **spec))
                restored = True
            except HTTPException as error:
                print(
                    f"V{version} {spec.get('inference_queue', '')} recovery failed: {error.detail}",
                    flush=True,
                )
            finally:
                telemetry.context.reset(ctx)
        if not restored:
            raise RuntimeError(f"No available replica for V{version}")


def run(native, clickhouse, children):
    os.environ.setdefault("FLOW_OBSERVABILITY", f"http://127.0.0.1:{PORTS['observability']}")
    replicas = topology(native)
    ports = [port for _, port, _ in replicas]
    local_ch = not os.getenv("FLOW_CLICKHOUSE") and clickhouse
    if local_ch:
        ports.append(18123)
    if native and not os.getenv("FLOW_S3_ENDPOINT"):
        ports.append(MINIO_PORT)
    for port in ports:
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                raise RuntimeError(f"Local port {port} is already in use")
    if local_ch:
        local_clickhouse(children)
    if native:
        prepare_native(children)
    critical = []
    for name, port, zone in replicas:
        process = launch(name, port, zone, native, children)
        if name in ("control", "archive", "experiment", "gateway"):
            critical.append(process)
    restore_active_versions()
    print(CONTROL + "/", flush=True)
    while all(child.poll() is None for child in critical):
        time.sleep(1)
    raise RuntimeError("A required service exited")


def main():
    parser = argparse.ArgumentParser(description="Start the RecStoreFlow services on localhost")
    parser.add_argument("--native", action="store_true", help="use RecStore PS and MinIO")
    parser.add_argument(
        "--clickhouse", action="store_true", help="start local ClickHouse unless FLOW_CLICKHOUSE is set"
    )
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, shutdown)
    children = []
    try:
        run(args.native, args.clickhouse, children)
    except KeyboardInterrupt:
        pass
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
            child.wait()
