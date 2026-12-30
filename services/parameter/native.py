"""Local RecStore PS lifecycle. Clients own their training/inference workers."""

import os
import tempfile
import threading
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator

from recstore_runtime.processes import configure, running_ps, validate_checkpoint
from recstore_runtime.schema import TrainingOptions
from shared.http import service
from shared.storage import ROOT

SOURCE = Path(os.environ["RECSTORE_ROOT"]).resolve()
BUILD = Path(os.getenv("RECSTORE_BUILD", SOURCE / "build")).resolve()
sessions = {}
lock = threading.Lock()


class Allocation(BaseModel):
    owner: int = Field(gt=0)
    job: str | None = Field(None, pattern="^[a-f0-9]{32}$")
    options: TrainingOptions | None = None
    version: int | None = Field(None, gt=0)
    download: str | None = Field(None, pattern="^[a-f0-9]{32}$")

    @model_validator(mode="after")
    def valid(self):
        if not (
            (self.job and self.options and not self.version and not self.download)
            or (self.version and self.download and not self.job and not self.options)
        ):
            raise ValueError("需要训练任务或已下载的模型版本")
        return self


def release(token, failed=False):
    with lock:
        slot = sessions.pop(token, None)
    if slot:
        if failed:
            error = RuntimeError("Client failed")
            slot["resources"].__exit__(RuntimeError, error, None)
        else:
            slot["resources"].close()


def reap(stop):
    while not stop.wait(10):
        for token, slot in sessions.copy().items():
            if not Path(f"/proc/{slot['owner']}").exists():
                release(token, failed=True)


@asynccontextmanager
async def lifespan(app):
    stop = threading.Event()
    thread = threading.Thread(target=reap, args=(stop,), daemon=True)
    thread.start()
    yield
    stop.set()
    thread.join()
    for token in list(sessions):
        release(token)


app = service("parameter", lifespan)


@app.post("/allocate")
def allocate(req: Allocation):
    checkpoint = None
    if req.job:
        directory = ROOT.resolve() / "jobs" / req.job / "train"
        directory.mkdir(parents=True)
    else:
        checkpoint = ROOT.resolve() / "downloads" / str(req.version) / req.download
        if not checkpoint.is_dir():
            raise HTTPException(404, "请先下载模型")
        validate_checkpoint(checkpoint)
        directory = Path(tempfile.mkdtemp(prefix=f"serve-v{req.version}-", dir=ROOT.resolve()))
    token = uuid4().hex
    with ExitStack() as stack:
        config, servers = configure(SOURCE, directory, checkpoint, req.options)
        process = stack.enter_context(
            running_ps(BUILD / "bin/ps_server", directory, config, servers, req.version)
        )
        with lock:
            sessions[token] = dict(
                process=process, resources=stack.pop_all(), owner=req.owner, version=req.version, job=req.job
            )
    return dict(token=token, directory=str(directory), servers=servers, pid=process.pid)


@app.post("/release")
def close(body: dict):
    release(body["token"], failed=body.get("failed", False))
    return {"released": True}


@app.get("/sessions")
def listing():
    return [
        {
            "token": token,
            "ps_pid": slot["process"].pid,
            "healthy": slot["process"].poll() is None,
            "version": slot["version"],
            "job": slot["job"],
        }
        for token, slot in sessions.copy().items()
    ]
