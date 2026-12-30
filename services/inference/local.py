import numpy as np
from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError

from shared.http import call, service
from shared.ps_client import parameter_address

from . import deployment

app = service("inference")


@app.post("/restore")
def restore(body: dict):
    try:
        version = Version.model_validate(body).version
    except ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc

    def load():
        call(parameter_address() + "/restore", body)
        return None, None

    def healthy():
        return any(r["version"] == version for r in listing())

    return deployment.deploy(body, version, load, healthy, lambda: remove(version))


def remove(version):
    call(parameter_address() + "/unload", {"version": version})


@app.delete("/instances/{version}")
def unload(version: int, task: str | None = None):
    return deployment.unload(version, lambda: remove(version), task)


@app.post("/check")
def check(body: dict):
    return call(parameter_address() + "/check", body)


@app.get("/instances")
def listing():
    return call(parameter_address() + "/instances")


class Version(BaseModel):
    version: int = Field(ge=1, le=1000)


class Batch(Version):
    pairs: list[tuple[int, int]] = Field(min_length=1, max_length=4096)


@app.post("/score")
def score(batch: Batch):
    pairs = np.asarray(batch.pairs)
    if pairs.min() < 0 or pairs.max() >= 64:
        raise HTTPException(422, "IDs must be in [0,63]")
    rows, indices = np.unique(pairs + [0, 64], return_inverse=True)
    vectors = call(parameter_address() + "/pull", {"version": batch.version, "rows": rows.tolist()})[
        "vectors"
    ]
    vectors = np.asarray(vectors, dtype="float32")[indices.reshape(-1, 2)]
    logits = (vectors[:, 0] * vectors[:, 1]).sum(axis=1)
    return {"scores": (1 / (1 + np.exp(-logits))).tolist()}
