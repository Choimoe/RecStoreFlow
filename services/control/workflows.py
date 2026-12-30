import json
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from recstore_runtime.schema import TrainingOptions
from shared import telemetry
from shared.http import invoke
from shared.storage import database

router = APIRouter()
ACTIONS = {
    "training": {"train"},
    "inference": {"restore", "check"},
    "parameter": {"train", "restore", "check"},
    "archive": {"save", "load"},
    "experiment": {"route", "replay", "select"},
}
DEFAULTS = {
    "backup": ["training.train", "archive.save"],
    "publish": ["archive.load", "inference.restore", "inference.check", "experiment.route"],
    "evaluate": ["experiment.replay"],
}

with database("control") as conn:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS flows(name TEXT, revision INTEGER, steps TEXT, PRIMARY KEY(name, revision));
        CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, name TEXT, revision INTEGER,
            started REAL, status TEXT, trace TEXT);
    """)
    if "params" not in {row["name"] for row in conn.execute("PRAGMA table_info(flows)")}:
        conn.execute("ALTER TABLE flows ADD COLUMN params TEXT DEFAULT '{}'")
    if "appkey" not in {row["name"] for row in conn.execute("PRAGMA table_info(runs)")}:
        conn.execute("ALTER TABLE runs ADD COLUMN appkey TEXT")
    conn.execute("UPDATE runs SET status='interrupted' WHERE status='running'")
    for name, steps in DEFAULTS.items():
        conn.execute(
            "INSERT OR IGNORE INTO flows(name,revision,steps) VALUES (?,1,?)", (name, json.dumps(steps))
        )


class Parameters(TrainingOptions, extra="forbid"):
    creator: str | None = Field(None, pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    training_queue: str | None = Field(None, pattern="^(bj|sh|gz)-recstore-training$")
    inference_queue: str | None = Field(None, pattern="^(bj|sh|gz)-recstore-inference$")
    training_cpu: int | None = Field(None, ge=1, le=4096)
    training_memory: int | None = Field(None, ge=1, le=65536)
    training_gpu: int | None = Field(None, ge=0, le=512)
    inference_cpu: int | None = Field(None, ge=1, le=4096)
    inference_memory: int | None = Field(None, ge=1, le=65536)
    inference_gpu: int | None = Field(None, ge=0, le=512)
    config_id: int | None = Field(default=None, ge=1)
    dataset_id: int | None = Field(default=None, ge=1)
    version: int | None = Field(default=None, ge=1)
    percent: int | None = Field(default=None, ge=1, le=100)


class Definition(BaseModel):
    steps: list[str] = Field(min_length=1, max_length=16)
    params: Parameters = Field(default_factory=Parameters)


@router.put("/flows/{name}")
def deploy(name: str, definition: Definition):
    if len(name) > 48 or not name.replace("-", "").replace("_", "").isalnum():
        raise HTTPException(422, "使用中文、字母、数字、下划线或短横线，最多 48 字符")
    for step in definition.steps:
        target, _, action = step.partition(".")
        if action not in ACTIONS.get(target, set()):
            raise HTTPException(422, f"Invalid action: {step}")
    with database("control") as conn:
        conn.execute("BEGIN IMMEDIATE")
        revision = conn.execute(
            "SELECT coalesce(max(revision),0)+1 FROM flows WHERE name=?", (name,)
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO flows(name,revision,steps,params) VALUES (?,?,?,?)",
            (
                name,
                revision,
                json.dumps(definition.steps),
                definition.params.model_dump_json(exclude_unset=True, exclude_none=True),
            ),
        )
    return {"name": name, "revision": revision}


@router.get("/flows")
def flows():
    with database("control") as conn:
        return [
            dict(row) | {"steps": json.loads(row["steps"]), "params": json.loads(row["params"])}
            for row in conn.execute("SELECT * FROM flows ORDER BY revision DESC, rowid DESC")
        ]


@router.get("/runs")
def runs():
    with database("control") as conn:
        return [
            dict(row) | {"trace": json.loads(row["trace"])}
            for row in conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 50")
        ]


@router.post("/flows/{name}/run")
def run(name: str, inputs: dict, revision: int | None = None):
    with database("control") as conn:
        flow = conn.execute(
            """SELECT * FROM flows WHERE name=? AND (? IS NULL OR revision=?)
                              ORDER BY revision DESC LIMIT 1""",
            (name, revision, revision),
        ).fetchone()
        if not flow:
            raise HTTPException(404, "Unknown flow")
        steps = json.loads(flow["steps"])
        if not telemetry.context.get().get("explicit"):
            telemetry.context.get()["appkey"] = (
                telemetry.TRAIN
                if any(
                    step in ("training.train", "parameter.train", "archive.save", "experiment.replay")
                    for step in steps
                )
                else telemetry.ONLINE
            )
        run_id = conn.execute(
            "INSERT INTO runs(name,revision,started,status,trace,appkey) VALUES (?,?,?,'running','[]',?)",
            (name, flow["revision"], time.time(), telemetry.context.get()["appkey"]),
        ).lastrowid
    inputs = json.loads(flow["params"]) | inputs
    trace = []
    status = "failed"
    try:
        for step in steps:
            target, action = step.split(".")
            started = time.monotonic()
            trace.append({"step": step, "ok": None, "started": time.time()})
            with database("control") as conn:
                conn.execute("UPDATE runs SET trace=? WHERE id=?", (json.dumps(trace), run_id))
            result = invoke(target, action, inputs)
            inputs.update(result)
            trace[-1].update(
                ok=True,
                seconds=time.monotonic() - started,
                output={key: value for key, value in result.items() if key != "weights"},
            )
        status = "completed"
    except HTTPException as error:
        trace[-1].update(ok=False, error=error.detail, seconds=time.monotonic() - started)
        raise
    finally:
        with database("control") as conn:
            conn.execute("UPDATE runs SET status=?,trace=? WHERE id=?", (status, json.dumps(trace), run_id))
    inputs.pop("weights", None)
    return {"run": run_id, "revision": flow["revision"], "result": inputs}
