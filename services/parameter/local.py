import os
import time
from threading import Lock

import numpy as np
from fastapi import HTTPException
from pydantic import BaseModel, Field

from shared.http import service

app = service("parameter")
lock = Lock()
loaded = {}
client = None
TABLE = "recstoreflow_demo"
if os.getenv("FLOW_PS", "local") == "recstore":
    import torch
    from recstore.KVClient import RecStoreClient

    client = RecStoreClient()
    client.init_data(name=TABLE, shape=(128 * 1001, 8), dtype=torch.float32, initialize_values=False)


class Version(BaseModel):
    version: int = Field(ge=1, le=1000)


class Snapshot(Version):
    weights: list[list[float]]


def read(version, rows):
    if version not in loaded:
        raise HTTPException(409, "Restore version before serving")
    if client is None:
        return loaded[version][rows]
    keys = torch.tensor(rows, dtype=torch.int64) + 128 * version
    return client.pull(TABLE, keys).detach().cpu().numpy()


def write_verified(version, values):
    if client is not None:
        keys = torch.arange(128) + version * 128
        client.push(TABLE, keys, torch.from_numpy(values))
    loaded[version] = values
    try:
        for attempt in range(30):
            restored = read(version, list(range(128)))
            if np.array_equal(restored, values):
                return restored
            time.sleep(0.05)
        raise HTTPException(503, "Parameter readback failed")
    except Exception:
        loaded.pop(version, None)
        raise


@app.post("/restore")
def restore(snapshot: Snapshot):
    values = np.array(snapshot.weights, dtype="float32")
    if values.shape != (128, 8) or not np.isfinite(values).all():
        raise HTTPException(422, "Invalid embedding table")
    version = snapshot.version
    with lock:
        if version in loaded and not np.array_equal(loaded[version], values):
            raise HTTPException(409, "Immutable version")
        write_verified(version, values)
    return {"restored": version}


@app.post("/check")
def check(snapshot: Version):
    with lock:
        values = read(snapshot.version, list(range(128)))
        if not np.array_equal(values, loaded[snapshot.version]):
            raise HTTPException(503, "Parameter mismatch")
    return {"checked": snapshot.version}


class Pull(Version):
    rows: list[int] = Field(min_length=1, max_length=128)


@app.post("/pull")
def pull(batch: Pull):
    if min(batch.rows) < 0 or max(batch.rows) >= 128:
        raise HTTPException(422, "Invalid row")
    with lock:
        return {"vectors": read(batch.version, batch.rows).tolist()}


class TrainingSnapshot(BaseModel):
    weights: list[list[float]]


@app.post("/snapshot")
def snapshot(body: TrainingSnapshot):
    values = np.array(body.weights, dtype="float32")
    if values.shape != (128, 8) or not np.isfinite(values).all():
        raise HTTPException(422, "Invalid training snapshot")
    with lock:
        # Slot 0 is temporary and must never appear in the serving inventory.
        try:
            return {"weights": write_verified(0, values).tolist()}
        finally:
            loaded.pop(0, None)


@app.get("/instances")
def listing():
    with lock:
        return [{"version": v, "healthy": True} for v in loaded]


@app.post("/unload")
def unload(ref: Version):
    with lock:
        loaded.pop(ref.version, None)
    return {"unloaded": ref.version}
