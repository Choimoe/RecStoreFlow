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

from common import CONTROL, PORTS, call, invoke


def local_clickhouse():
    directory = Path(__file__).resolve().parent / "data/ch"
    binary = directory / "clickhouse"
    if not binary.is_file():
        raise RuntimeError("Missing data/ch/clickhouse. See README for local ClickHouse setup.")
    config = Path(__file__).resolve().with_name("clickhouse-local.xml")
    endpoint = "http://127.0.0.1:18123"
    with (directory / "server.log").open("a") as log:
        process = subprocess.Popen([binary, "server", "--config-file="+str(config)], cwd=directory,
                                   env=dict(os.environ, CLICKHOUSE_WATCHDOG_ENABLE="0"),
                                   stdout=log, stderr=subprocess.STDOUT)
    children.append(process)
    for _ in range(100):
        if process.poll() is not None:
            break
        try:
            if requests.get(endpoint+"/ping", timeout=1).text.strip() == "Ok.":
                os.environ["FLOW_CLICKHOUSE"] = endpoint
                return process
        except requests.RequestException:
            pass
        time.sleep(.2)
    raise RuntimeError(f"Local ClickHouse startup failed: {directory}/server.log")


def minio(directory):
    if os.getenv("FLOW_S3_ENDPOINT"):
        if not os.getenv("FLOW_BUCKET"):
            raise RuntimeError("External MinIO requires FLOW_BUCKET and an existing bucket")
        return
    import boto3

    binary = shutil.which("minio")
    if not binary:
        raise RuntimeError("Activate the virtual environment with minio on PATH")
    endpoint = "http://127.0.0.1:18710"
    user = "recstoreflow"
    password = secrets.token_urlsafe(32)
    directory.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, MINIO_ROOT_USER=user, MINIO_ROOT_PASSWORD=password, MINIO_BROWSER="off")
    with (directory / "minio.log").open("a") as log:
        process = subprocess.Popen([binary, "server", directory / "objects", "--address", "127.0.0.1:18710"],
                                   env=env, stdout=log, stderr=subprocess.STDOUT)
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
    os.environ.update(FLOW_S3_ENDPOINT=endpoint, FLOW_BUCKET="recstoreflow",
                      AWS_ACCESS_KEY_ID=user, AWS_SECRET_ACCESS_KEY=password, AWS_DEFAULT_REGION="us-east-1")
    os.environ.pop("AWS_SESSION_TOKEN", None)
    store = boto3.client("s3", endpoint_url=endpoint)
    if not any(bucket["Name"] == "recstoreflow" for bucket in store.list_buckets()["Buckets"]):
        store.create_bucket(Bucket="recstoreflow")


def shutdown(signum, frame):
    raise KeyboardInterrupt

children = []
native = "--native" in sys.argv
signal.signal(signal.SIGTERM, shutdown)
try:
    os.environ.setdefault("FLOW_OBSERVABILITY", f"http://127.0.0.1:{PORTS['observability']}")
    replicas = [(name, PORTS[name], None) for name in
                ("control", "observability", "configuration", "dataset", "parameter", "archive", "training", "experiment", "inference")]
    if native or os.getenv("FLOW_PS", "local") != "recstore":
        replicas += [(role, PORTS[role]+10*i, zone) for i,zone in enumerate(("b","c"),1)
                     for role in ("parameter","inference")]
    replicas.append(("gateway",PORTS["gateway"],None))
    ports = [port for _,port,_ in replicas]
    peers = set()
    local_ch = not os.getenv("FLOW_CLICKHOUSE") and "--clickhouse" in sys.argv
    if local_ch:
        ports.append(18123)
    if native and not os.getenv("FLOW_S3_ENDPOINT"):
        ports.append(18710)
    for port in ports:
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                raise RuntimeError(f"Local port {port} is already in use")
    storage = local_clickhouse() if local_ch else None
    if native:
        local = Path(__file__).resolve().parent / "data/perf"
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
        minio(directory)
    for name, port, zone in replicas:
        module = "native_" + name if native and name in ("archive", "parameter", "inference") else name
        env = os.environ.copy()
        if name in ("parameter","inference"):
            env.update(FLOW_IDC="idc-"+(zone or "a"), FLOW_INSTANCE=name+"-"+(zone or "01"))
        env["FLOW_NATIVE"] = "1" if native else "0"
        if name != "observability":
            for key in ("FLOW_CH_PASSWORD", "FLOW_CH_USER", "FLOW_CLICKHOUSE"):
                env.pop(key, None)
        if name not in ("archive","dataset"):
            for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
                env.pop(key, None)
        process = subprocess.Popen([sys.executable, "-m", "uvicorn", module + ":app",
                                    "--port", str(port), "--log-level", "warning"], env=env, start_new_session=True)
        children.append(process)
        if name in ("parameter","inference","training","dataset","configuration"):
            peers.add(process)
        if name == "observability":
            observer = process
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
    for version in call(f"http://127.0.0.1:{PORTS['experiment']}/active")["versions"]:
        snapshot = invoke("archive", "load", {"version": version})
        invoke("inference", "restore", dict(snapshot, version=version))
    print(CONTROL + "/", flush=True)
    while all(child.poll() is None for child in children if child not in (observer, storage) and child not in peers):
        time.sleep(1)
except KeyboardInterrupt:
    pass
finally:
    for child in reversed(children):
        if child.poll() is None:
            child.terminate()
        child.wait()
