"""Immutable, validated recommendation data snapshots."""

import hashlib
import json
import os
import time
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, Field

from shared.http import service
from shared.storage import ROOT, database

from .sources import LIMIT, prepare

app = service("dataset")
bucket = os.getenv("FLOW_BUCKET")
local = ROOT / "datasets"
local.mkdir(exist_ok=True)
store = None
if bucket:
    import boto3

    store = boto3.client("s3", endpoint_url=os.getenv("FLOW_S3_ENDPOINT"))

with database("dataset") as db:
    db.execute("""CREATE TABLE IF NOT EXISTS datasets(
        id INTEGER PRIMARY KEY, name TEXT, revision INTEGER, created REAL, source TEXT, uri TEXT,
        digest TEXT, training INTEGER, validation INTEGER, positives INTEGER,
        UNIQUE(name,revision))""")

    if "details" not in {r["name"] for r in db.execute("PRAGMA table_info(datasets)")}:
        db.execute("ALTER TABLE datasets ADD COLUMN details TEXT DEFAULT '{}'")


class Source(BaseModel):
    source: Literal["csv", "parquet", "s3", "hdfs"] = "csv"
    format: Literal["auto", "csv", "parquet"] = "auto"
    content: str = Field(default="", max_length=4 * ((LIMIT + 2) // 3))
    path: str = Field(default="", max_length=2048)


class Import(Source):
    name: str = Field(pattern=r"^[\w.-]{1,48}$")
    preview_digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def metadata(row):
    return dict(row) | {"details": json.loads(row["details"])}


def snapshot(req):
    groups, details = prepare(req, store, bucket)
    payload = json.dumps(groups, separators=(",", ":")).encode()
    return groups, details, payload, hashlib.sha256(payload).hexdigest()


@app.post("/preview")
def preview(req: Source):
    groups, details, _, digest = snapshot(req)
    return {
        "details": details,
        "digest": digest,
        "training": len(groups["train"]),
        "validation": len(groups["validation"]),
        "rows": {key: values[:6] for key, values in groups.items()},
    }


@app.get("/datasets")
def listing():
    with database("dataset") as db:
        return [metadata(r) for r in db.execute("SELECT * FROM datasets ORDER BY id DESC")]


@app.post("/datasets")
def create(req: Import):
    groups, details, payload, digest = snapshot(req)
    if req.preview_digest and req.preview_digest != digest:
        raise HTTPException(409, "预览后数据已变化，请重新预览")
    key = "datasets/" + uuid4().hex + ".json"
    if bucket:
        store.put_object(Bucket=bucket, Key=key, Body=payload)
        uri = f"s3://{bucket}/{key}"
    else:
        (ROOT / key).write_bytes(payload)
        uri = key
    with database("dataset") as db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute(
            "SELECT coalesce(max(revision),0)+1 FROM datasets WHERE name=?", (req.name,)
        ).fetchone()[0]
        uid = db.execute(
            "INSERT INTO datasets VALUES(NULL,?,?,?,?,?,?,?,?,?,?)",
            (
                req.name,
                version,
                time.time(),
                req.source,
                uri,
                digest,
                len(groups["train"]),
                len(groups["validation"]),
                sum(v[2] for rows in groups.values() for v in rows),
                json.dumps(details),
            ),
        ).lastrowid
        return metadata(db.execute("SELECT * FROM datasets WHERE id=?", (uid,)).fetchone())


class Ref(BaseModel):
    id: int = Field(gt=0)


@app.post("/read")
def read(ref: Ref):
    with database("dataset") as db:
        meta = db.execute("SELECT * FROM datasets WHERE id=?", (ref.id,)).fetchone()
    if not meta:
        raise HTTPException(404, "数据集版本不存在")
    uri = meta["uri"]
    try:
        if uri.startswith("s3://"):
            if not bucket or not uri.startswith(f"s3://{bucket}/"):
                raise ValueError("Bucket changed")
            payload = store.get_object(Bucket=bucket, Key=uri.split("/", 3)[3])["Body"].read(LIMIT + 1)
        else:
            payload = (ROOT / uri).read_bytes()
    except Exception as error:
        raise HTTPException(409, "数据集快照不可读取") from error
    if hashlib.sha256(payload).hexdigest() != meta["digest"]:
        raise HTTPException(409, "数据集快照校验失败")
    return {"meta": metadata(meta), "rows": json.loads(payload)}
