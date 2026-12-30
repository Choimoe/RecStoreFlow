"""One raw sample per row. Query only bounded, aggregated series."""

import json
import math
import os
import time
from contextlib import closing

import requests

from shared.storage import database

URL = os.getenv("FLOW_CLICKHOUSE")
FIELDS = "stamp appkey service instance idc env job name kind unit value status".split()
TABLE = "recflow_samples"
RETENTION = 7 * 86400 * 1000000


def clickhouse(sql, params=None, body=b""):
    options = {"query": sql, "output_format_json_quote_64bit_integers": 0}
    options.update({"param_" + k: v for k, v in (params or {}).items()})
    response = requests.post(
        URL,
        params=options,
        data=body,
        timeout=(2, 10),
        auth=(os.getenv("FLOW_CH_USER", "default"), os.getenv("FLOW_CH_PASSWORD", "")),
    )
    if not response.ok:
        raise RuntimeError(response.text[:400])
    return [json.loads(line) for line in response.content.splitlines()]


def setup():
    if URL:
        clickhouse(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
            stamp Int64, appkey LowCardinality(String), service LowCardinality(String),
            instance LowCardinality(String), idc LowCardinality(String), env LowCardinality(String),
            job String, name LowCardinality(String), kind LowCardinality(String),
            unit LowCardinality(String), value Float64, status UInt16)
            ENGINE=MergeTree PARTITION BY toDate(fromUnixTimestamp64Micro(stamp))
            ORDER BY (appkey,service,kind,name,stamp)
            TTL toDateTime(intDiv(stamp,1000000)) + INTERVAL 7 DAY""")
    else:
        with closing(database("telemetry")) as conn:
            conn.executescript(f"""PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS {TABLE} (stamp INTEGER, appkey TEXT, service TEXT,
                instance TEXT, idc TEXT, env TEXT, job TEXT, name TEXT, kind TEXT,
                unit TEXT, value REAL, status INTEGER);
                CREATE INDEX IF NOT EXISTS samples_stamp ON {TABLE}(stamp);
                CREATE INDEX IF NOT EXISTS samples_name ON {TABLE}(name,stamp);""")


def write(rows):
    if URL:
        clickhouse(
            f"INSERT INTO {TABLE} FORMAT JSONEachRow",
            body=b"\n".join(row.model_dump_json().encode() for row in rows),
        )
    else:
        with closing(database("telemetry")) as conn, conn:
            conn.executemany(
                f"INSERT INTO {TABLE} VALUES ({','.join(':' + f for f in FIELDS)})",
                [row.model_dump() for row in rows],
            )
            conn.execute(f"DELETE FROM {TABLE} WHERE stamp<?", (time.time_ns() // 1000 - RETENTION,))


class Quantile:
    def __init__(self):
        self.values = []

    def step(self, value, fraction):
        self.values.append(value)
        self.fraction = fraction

    def finalize(self):
        return sorted(self.values)[int(len(self.values) * self.fraction)]


def query(filters, fields, group="", order="", limit=500):
    conditions = ["stamp>=:start", "stamp<=:end"]
    args = {"end": filters["end"], "start": filters["end"] - filters["seconds"] * 1000000}
    conditions.append("kind='request'" if filters["quality"] else "kind!='request'")
    for key in ("appkey", "service", "instance", "idc", "env", "job", "name", "kind", "unit"):
        if filters.get(key):
            args[key] = filters[key]
            conditions.append(f"{key}=:{key}")
    sql = f"SELECT {fields} FROM {TABLE} WHERE " + " AND ".join(conditions)
    if group:
        sql += " GROUP BY " + group
    if order:
        sql += " ORDER BY " + order
    sql += f" LIMIT {limit}"
    if URL:
        for key in args:
            sql = sql.replace(":" + key, "{" + key + (":Int64}" if key in ("start", "end") else ":String}"))
        return clickhouse(sql + " FORMAT JSONEachRow", args)
    with closing(database("telemetry")) as conn:
        conn.create_aggregate("quantile", 2, Quantile)
        return [dict(row) for row in conn.execute(sql, args)]


def stats():
    def quantile(f):
        return f"quantileExact({f})(value)" if URL else f"quantile(value,{f})"

    return (
        f"count(*) AS samples, avg(value) AS mean, sum(value) AS total, "
        f"sum(status>=400) AS failures, {quantile(0.99)} AS p99, {quantile(0.999)} AS p999"
    )


def series(filters):
    width = max(1, math.ceil(filters["seconds"] / 120))
    size = width * 1000000
    bucket = f"intDiv(stamp,{size})" if URL else f"(stamp/{size})"
    rows = query(filters, f"{bucket}*{width} AS ts, " + stats(), "ts", "ts")
    return {"width": width, "points": rows}
