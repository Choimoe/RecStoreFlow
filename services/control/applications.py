from typing import Literal

from fastapi import APIRouter, HTTPException, Path
from pydantic import BaseModel, Field

from shared.catalog import KEY, Source, applications
from shared.storage import database
from shared.telemetry import ONLINE, TRAIN

router = APIRouter()

with database("control") as conn:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS applications(appkey TEXT PRIMARY KEY, title TEXT, workload TEXT);
        CREATE TABLE IF NOT EXISTS sources(source_id TEXT PRIMARY KEY, appkey TEXT, service TEXT,
            instance TEXT, idc TEXT, env TEXT, job TEXT);
    """)
    conn.executemany(
        "INSERT OR IGNORE INTO applications VALUES (?,?,?)",
        [(TRAIN, "RecStore 离线训练", "offline"), (ONLINE, "RecStore 在线推理", "online")],
    )


class Application(BaseModel):
    title: str = Field(min_length=1, max_length=80)
    workload: Literal["online", "offline"]


router.add_api_route("/applications", applications, methods=["GET"])


@router.put("/applications/{appkey}")
def save_application(body: Application, appkey: str = Path(pattern=KEY)):
    with database("control") as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT workload FROM applications WHERE appkey=?", (appkey,)).fetchone()
        if row and row[0] != body.workload:
            raise HTTPException(409, "已有应用不能更改线上或线下归属")
        if row:
            db.execute("UPDATE applications SET title=? WHERE appkey=?", (body.title, appkey))
        else:
            db.execute("INSERT INTO applications VALUES (?,?,?)", (appkey, body.title, body.workload))
    return {"appkey": appkey, **body.model_dump()}


@router.put("/sources/{source_id}")
def save_source(body: Source, source_id: str = Path(pattern=KEY)):
    with database("control") as db:
        if not db.execute("SELECT 1 FROM applications WHERE appkey=?", (body.appkey,)).fetchone():
            raise HTTPException(404, "未知应用")
        db.execute(
            "INSERT OR REPLACE INTO sources VALUES (?,?,?,?,?,?,?)",
            (source_id, body.appkey, body.service, body.instance, body.idc, body.env, body.job),
        )
    return {"path": "/report/" + source_id}


@router.get("/sources")
def sources():
    with database("control") as db:
        return [dict(row) for row in db.execute("SELECT * FROM sources")]
