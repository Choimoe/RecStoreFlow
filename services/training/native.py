"""Run a training worker in the temporary PS session directory."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from recstore_runtime.processes import WORKER, worker_env
from shared import scheduler
from shared.ps_client import allocate

NAME = "native"


def train(token, options, lineage, rows):

    source = Path(os.environ["RECSTORE_ROOT"]).resolve()
    build = Path(os.getenv("RECSTORE_BUILD", source / "build")).resolve()
    with allocate(idc=lineage["idc"], job=token, options=options.model_dump()) as session:
        directory = Path(session["directory"])
        (directory / "lineage.json").write_text(json.dumps(lineage))
        if rows:
            (directory / "dataset.json").write_text(json.dumps(rows))
        env = worker_env(source, directory / "config.json", build)
        with (directory / "worker.log").open("w") as log:
            worker = subprocess.Popen(
                [sys.executable, WORKER, "train", build / "lib/lib_recstore_ops.so"],
                cwd=directory,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            try:
                scheduler.running(token, [worker.pid, session["pid"]], directory)
                deadline = time.monotonic() + 180
                while worker.poll() is None:
                    scheduler.poll(token)
                    if time.monotonic() > deadline:
                        raise TimeoutError
                    time.sleep(0.2)
                if worker.returncode:
                    raise subprocess.CalledProcessError(worker.returncode, worker.args)
            finally:
                if worker.poll() is None:
                    worker.kill()
                    worker.wait()
        result = json.loads((directory / "result.json").read_text())
        points = [json.loads(line) for line in (directory / "training.jsonl").read_text().splitlines()]
        perf = {}
        for key in ("step_ms", "throughput", "checkpoint_ms"):
            samples = [row[key] for row in points if key in row]
            if samples:
                perf[key] = sum(samples) / len(samples)
        return dict(loss=result["after"], curve=result["curve"], validation=result["validation"], perf=perf)
