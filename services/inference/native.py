import json
import os
import socket
import subprocess
import sys
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from threading import Lock

import psutil
from fastapi import HTTPException
from pydantic import BaseModel, Field

from recstore_runtime.processes import WORKER, worker_env
from recstore_runtime.schema import COUNT
from shared.http import call, service
from shared.ps_client import active_sessions, allocate
from shared.settings import PORTS
from shared.storage import route_lock

SOURCE = Path(os.environ["RECSTORE_ROOT"]).resolve()
BUILD = Path(os.getenv("RECSTORE_BUILD", SOURCE / "build")).resolve()
instances = {}
management = Lock()


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


class Instance:
    def __init__(self, snapshot):
        self.lock = Lock()
        with ExitStack() as stack:
            session = stack.enter_context(allocate(version=snapshot.version, download=snapshot.download))
            self.token = session["token"]
            self.ps = psutil.Process(session["pid"])
            self.servers = session["servers"]
            directory = Path(session["directory"])
            config = directory / "config.json"
            log = stack.enter_context((directory / "worker.log").open("w"))
            channel, child = socket.socketpair()
            self.channel = stack.enter_context(channel)
            self.incoming = stack.enter_context(channel.makefile("rb"))
            channel.settimeout(45)
            with child:
                descriptor = child.fileno()
                self.worker = subprocess.Popen(
                    [sys.executable, WORKER, "listen", BUILD / "lib/lib_recstore_ops.so", str(descriptor)],
                    pass_fds=(descriptor,),
                    cwd=directory,
                    env=worker_env(SOURCE, config, BUILD),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            stack.callback(stop, self.worker)
            self.digest = json.loads(self.incoming.readline())["parameters"]
            if self.digest != snapshot.parameters:
                raise HTTPException(409, "Restored PS differs from training parameters")
            channel.settimeout(10)
            self.resources = stack.pop_all()

    def alive(self):
        return self.ps.is_running() and self.worker.poll() is None

    def close(self):
        with self.lock:
            self.resources.close()

    def score(self, pairs):
        with self.lock:
            if not self.alive():
                raise HTTPException(503, "Inference instance stopped")
            try:
                self.channel.sendall(json.dumps(pairs).encode() + b"\n")
                return json.loads(self.incoming.readline())
            except (OSError, ValueError) as error:
                stop(self.worker)
                raise HTTPException(503, "Inference worker unavailable") from error


@asynccontextmanager
async def lifespan(app):
    yield
    for instance in instances.values():
        instance.close()


app = service("inference", lifespan)


class Version(BaseModel):
    version: int = Field(gt=0)


class Restore(Version):
    download: str = Field(pattern="^[a-f0-9]{32}$")
    parameters: str = Field(pattern="^[a-f0-9]{64}$")


class Batch(Version):
    pairs: list[tuple[int, int]] = Field(min_length=1, max_length=4096)


@app.get("/instances")
def listing():
    tokens = active_sessions()
    return [
        {
            "version": version,
            "ps_pid": instance.ps.pid,
            "worker_pid": instance.worker.pid,
            "ports": [server["port"] for server in instance.servers],
            "healthy": instance.alive() and instance.token in tokens,
            "parameters": instance.digest,
        }
        for version, instance in instances.copy().items()
    ]


@app.post("/restore")
def restore(snapshot: Restore):
    version = snapshot.version
    with management:
        old = instances.get(version)
        if old and old.alive() and old.token in active_sessions():
            if old.digest != snapshot.parameters:
                raise HTTPException(409, "Immutable version")
        else:
            if old:
                old.close()
            instances[version] = Instance(snapshot)
    return {"restored": version}


@app.post("/check")
def check(ref: Version):
    score(Batch(version=ref.version, pairs=[(0, 0)]))
    return {"checked": ref.version}


@app.post("/score")
def score(batch: Batch):
    instance = instances.get(batch.version)
    if not instance:
        raise HTTPException(409, "Restore before serving")
    if any(not 0 <= key < COUNT for pair in batch.pairs for key in pair):
        raise HTTPException(422, "Invalid user or item")
    return instance.score(batch.pairs)


@app.delete("/instances/{version}")
def unload(version: int):
    with route_lock(), management:
        current = call(f"http://127.0.0.1:{PORTS['experiment']}/active")
        if version in current["versions"]:
            raise HTTPException(409, "Cannot stop a routed version")
        instance = instances.pop(version, None)
        if instance:
            instance.close()
    return {"unloaded": version}
