import hashlib
import json
import os
import tempfile
from pathlib import Path
from uuid import uuid4

import boto3
from botocore.config import Config
from fastapi import HTTPException
from pydantic import BaseModel, Field

from recstore_runtime.processes import validate_checkpoint
from shared import scheduler
from shared.http import service
from shared.storage import ROOT, database

app = service("archive")
bucket = os.environ["FLOW_BUCKET"]
store = boto3.client(
    "s3",
    endpoint_url=os.environ["FLOW_S3_ENDPOINT"],
    config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 2}),
)
with database("catalog") as conn:
    conn.execute("""CREATE TABLE IF NOT EXISTS versions(
        version INTEGER PRIMARY KEY AUTOINCREMENT, prefix TEXT UNIQUE, checkpoint_id TEXT,
        epochs INTEGER, step INTEGER, loss REAL, parameters TEXT, files TEXT,
        created TEXT DEFAULT CURRENT_TIMESTAMP)""")
    if "training" not in {row["name"] for row in conn.execute("PRAGMA table_info(versions)")}:
        conn.execute("ALTER TABLE versions ADD COLUMN training TEXT")


class Training(BaseModel):
    training: str = Field(pattern="^[a-f0-9]{32}$")


class Ref(BaseModel):
    version: int = Field(gt=0)


def version_info(row):
    info = dict(row)
    info["files"] = json.loads(info["files"])
    if info["training"]:
        info["training"] = json.loads(info["training"])
    info["uri"] = f"s3://{bucket}/{info['prefix']}/"
    return info


@app.get("/versions")
def versions():
    with database("catalog") as conn:
        return [version_info(row) for row in conn.execute("SELECT * FROM versions ORDER BY version DESC")]


@app.get("/versions/{version}")
def lookup(version: int):
    with database("catalog") as conn:
        row = conn.execute("SELECT * FROM versions WHERE version=?", (version,)).fetchone()
    if not row:
        raise HTTPException(404, "Unknown model version")
    return version_info(row)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download(prefix, directory, files):
    for part in files:
        path = directory / part["name"]
        store.download_file(bucket, f"{prefix}/{path.name}", str(path))
        if path.stat().st_size != part["size"] or digest(path) != part["sha256"]:
            raise HTTPException(409, f"Invalid archive object: {path.name}")
    validate_checkpoint(directory)


@app.post("/save")
def save(job: Training):
    directory = ROOT.resolve() / "jobs" / job.training / "train"
    if not (directory / "result.json").is_file():
        raise HTTPException(404, "Training job not found")
    result = json.loads((directory / "result.json").read_text())
    path = Path(result["checkpoint"])
    manifest = validate_checkpoint(path)
    prefix = f"mf/{uuid4().hex}"
    files = []
    for name in [part["name"] for part in manifest["files"]] + ["manifest.json"]:
        source = path / name
        files.append({"name": name, "size": source.stat().st_size, "sha256": digest(source)})
        store.upload_file(str(source), bucket, f"{prefix}/{name}")
    with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
        download(prefix, Path(temporary), files)
    with database("catalog") as conn:
        version = conn.execute(
            """INSERT INTO versions(prefix,checkpoint_id,epochs,step,loss,parameters,files)
            VALUES (?,?,?,?,?,?,?)""",
            (
                prefix,
                manifest["checkpoint_id"],
                result["epochs"],
                manifest["step"],
                result["after"],
                result["parameters"],
                json.dumps(files),
            ),
        ).lastrowid
        conn.execute(
            "UPDATE versions SET training=? WHERE version=?",
            (json.dumps({"job": job.training, **manifest.get("extra", {})}), version),
        )
    scheduler.archived(job.training, version, f"s3://{bucket}/{prefix}/")
    return {"version": version, "uri": f"s3://{bucket}/{prefix}/"}


@app.post("/load")
def load(ref: Ref):
    info = lookup(ref.version)
    destination = ROOT.resolve() / "downloads" / str(ref.version)
    destination.mkdir(parents=True, exist_ok=True)
    token = uuid4().hex
    with tempfile.TemporaryDirectory(dir=destination) as temporary:
        staging = Path(temporary)
        download(info["prefix"], staging, info["files"])
        staging.rename(destination / token)
    return {"download": token, "parameters": info["parameters"]}
