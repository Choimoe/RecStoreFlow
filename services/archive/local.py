import hashlib
import json
import os

from fastapi import HTTPException
from pydantic import BaseModel

from shared import scheduler
from shared.http import service
from shared.storage import ROOT, database

app = service("archive")
bucket = os.getenv("FLOW_BUCKET")
if bucket:
    import boto3

    store = boto3.client("s3", endpoint_url=os.getenv("FLOW_S3_ENDPOINT"))

with database("archive") as conn:
    conn.execute("""CREATE TABLE IF NOT EXISTS snapshots(
        version INTEGER PRIMARY KEY AUTOINCREMENT, digest TEXT, epochs INTEGER,
        created TEXT DEFAULT CURRENT_TIMESTAMP)""")

    if "training" not in {row["name"] for row in conn.execute("PRAGMA table_info(snapshots)")}:
        conn.execute("ALTER TABLE snapshots ADD COLUMN training TEXT")


class Artifact(BaseModel):
    training: str | None = None
    lineage: dict | None = None
    weights: list[list[float]]
    epochs: int


class Ref(BaseModel):
    version: int


def fetch(digest):
    key = f"recstoreflow/{digest}.json"
    if bucket:
        data = store.get_object(Bucket=bucket, Key=key)["Body"].read()
    else:
        path = ROOT / key
        if not path.is_file():
            raise HTTPException(404, "Snapshot missing")
        data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise HTTPException(409, "Snapshot checksum mismatch")
    return data


@app.post("/save")
def save(artifact: Artifact):
    data = json.dumps(artifact.weights).encode()
    digest = hashlib.sha256(data).hexdigest()
    key = f"recstoreflow/{digest}.json"
    with database("archive") as conn:
        version = conn.execute(
            "INSERT INTO snapshots(digest,epochs,training) VALUES (?,?,?)",
            (digest, artifact.epochs, json.dumps(dict(job=artifact.training, lineage=artifact.lineage))),
        ).lastrowid
        if version > 1000:
            raise HTTPException(409, "Demo version limit reached")
        if bucket:
            store.put_object(Bucket=bucket, Key=key, Body=data)
        else:
            path = ROOT / key
            path.parent.mkdir(exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_bytes(data)
            temporary.replace(path)
        fetch(digest)
    scheduler.archived(artifact.training, version, key)
    return {"version": version, "digest": digest}


@app.post("/load")
def load(ref: Ref):
    with database("archive") as conn:
        row = conn.execute("SELECT * FROM snapshots WHERE version=?", (ref.version,)).fetchone()
    if not row:
        raise HTTPException(404, "Unknown version")
    return dict(row) | {"weights": json.loads(fetch(row["digest"]))}


@app.get("/versions")
def versions():
    with database("archive") as conn:
        return [
            dict(row) | {"training": json.loads(row["training"] or "null")}
            for row in conn.execute("SELECT * FROM snapshots ORDER BY version DESC")
        ]
