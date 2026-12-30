"""Read-only lookups of the shared application, source and instance registry."""

from pydantic import BaseModel, Field

from shared.storage import database

KEY = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$"


class Source(BaseModel):
    appkey: str = Field(pattern=KEY)
    service: str = Field(pattern=KEY)
    instance: str = Field(pattern=KEY)
    idc: str = Field(pattern=KEY)
    env: str = Field(pattern=KEY)
    job: str = Field(default="", max_length=96)


def applications():
    with database("control") as db:
        return [dict(row) for row in db.execute("SELECT * FROM applications ORDER BY rowid")]


def metric_source(source_id):
    with database("control") as db:
        return db.execute("SELECT * FROM sources WHERE source_id=?", (source_id,)).fetchone()


def inference_instances(env):
    with database("control") as db:
        return [
            dict(r)
            for r in db.execute(
                """SELECT r.instance,r.address,r.idc,r.env,
                (r.enabled AND s.enabled) AS enabled FROM replicas r JOIN services s ON s.name=r.name
                WHERE r.name='inference' AND r.env=? ORDER BY r.instance""",
                (env,),
            )
        ]
