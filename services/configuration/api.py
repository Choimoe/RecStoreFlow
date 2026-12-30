"""Append-only training presets. A rollback publishes a new revision."""

import json
import time

from fastapi import HTTPException
from pydantic import BaseModel, Field

from recstore_runtime.schema import TrainingOptions
from shared.http import call, service
from shared.settings import CONTROL
from shared.storage import database

app = service("configuration")

with database("configuration") as db:
    db.execute("""CREATE TABLE IF NOT EXISTS configs(
        id INTEGER PRIMARY KEY, appkey TEXT, name TEXT, revision INTEGER, params TEXT,
        created REAL, parent INTEGER, UNIQUE(appkey,name,revision))""")


class Params(TrainingOptions, extra="forbid"):
    pass


class Preset(BaseModel):
    appkey: str = Field(min_length=1, max_length=80)
    name: str = Field(pattern=r"^[\w.-]{1,48}$")
    params: Params


def decode(row):
    return dict(row) | {"params": json.loads(row["params"])}


@app.get("/configs")
def listing():
    with database("configuration") as db:
        return [decode(row) for row in db.execute("SELECT * FROM configs ORDER BY id DESC")]


def get_config(ref):
    with database("configuration") as db:
        row = db.execute("SELECT * FROM configs WHERE id=?", (ref,)).fetchone()
    if not row:
        raise HTTPException(404, "配置版本不存在")
    return decode(row)


def publish(body, parent=None):
    if not any(
        a["appkey"] == body.appkey and a["workload"] == "offline" for a in call(CONTROL + "/applications")
    ):
        raise HTTPException(422, "请选择已注册的线下应用")
    with database("configuration") as db:
        db.execute("BEGIN IMMEDIATE")
        rev = db.execute(
            "SELECT coalesce(max(revision),0)+1 FROM configs WHERE appkey=? AND name=?",
            (body.appkey, body.name),
        ).fetchone()[0]
        uid = db.execute(
            "INSERT INTO configs VALUES(NULL,?,?,?,?,?,?)",
            (body.appkey, body.name, rev, body.params.model_dump_json(), time.time(), parent),
        ).lastrowid
    return get_config(uid)


@app.post("/configs")
def create(body: Preset):
    return publish(body)


class Ref(BaseModel):
    id: int = Field(gt=0)


@app.post("/rollback")
def rollback(ref: Ref):
    return publish(Preset(**get_config(ref.id)), ref.id)


@app.post("/lookup")
def lookup(ref: Ref):
    return get_config(ref.id)
