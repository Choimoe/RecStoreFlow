"""Bounded local routing journal. One terminal outcome, zero or more attempts."""

import json
import logging
import sqlite3
import time
from collections import Counter, defaultdict

from shared.storage import database

ZONES = ("idc-a", "idc-b", "idc-c")
DEFAULT = dict(zip(ZONES, (60, 30, 10)))

with database("gateway") as db:
    db.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS policies(app TEXT, scope TEXT, weights TEXT, PRIMARY KEY(app,scope));
    CREATE TABLE IF NOT EXISTS events(ts REAL, app TEXT, scope TEXT, message TEXT);
    CREATE TABLE IF NOT EXISTS outcomes(
        id INTEGER PRIMARY KEY, ts REAL, app TEXT, source TEXT, origin TEXT, version INTEGER,
        destination TEXT, instance TEXT, latency REAL, status INTEGER, attempts TEXT);
    CREATE INDEX IF NOT EXISTS outcomes_window ON outcomes(app,source,ts);
    CREATE INDEX IF NOT EXISTS outcomes_time ON outcomes(ts);
    """)


def policies():
    with database("gateway") as db:
        return {
            (r["app"], r["scope"]): json.loads(r["weights"]) for r in db.execute("SELECT * FROM policies")
        }


def event(app, scope, message, weights=None):
    with database("gateway") as db:
        if weights is not None:
            db.execute("INSERT OR REPLACE INTO policies VALUES(?,?,?)", (app, scope, json.dumps(weights)))
        db.execute("INSERT INTO events VALUES(?,?,?,?)", (time.time(), app, scope, message))
        db.execute("DELETE FROM events WHERE rowid <= (SELECT max(rowid)-5000 FROM events)")


def record(app, source, origin, version, duration, status, attempts):
    last = attempts[-1] if status == 200 else {}
    try:
        with database("gateway") as db:
            row = db.execute(
                "INSERT INTO outcomes VALUES(NULL,?,?,?,?,?,?,?,?,?,?)",
                (
                    time.time(),
                    app,
                    source,
                    origin,
                    version,
                    last.get("idc"),
                    last.get("instance"),
                    duration,
                    status,
                    json.dumps(attempts),
                ),
            )
            if row.lastrowid % 500 == 0:
                db.execute(
                    "DELETE FROM outcomes WHERE ts<? OR id<=?", (time.time() - 86400, row.lastrowid - 250000)
                )
    except sqlite3.Error:
        logging.exception("Could not record routing decision")


def report(app, source, seconds, since, version):
    end = time.time()
    start = max(end - seconds, min(since, end))
    width = max(1, seconds // 60)
    stats = {z: dict(incoming=0, attempts=0, errors=0, served=0, diverted=0, failed=0) for z in ZONES}
    matrix = {z: dict.fromkeys(ZONES, 0) for z in ZONES}
    series = defaultdict(lambda: dict.fromkeys((*ZONES, "errors", "failed"), 0))
    latency = defaultdict(list)
    summary = dict(requests=0, failed=0, cross=0, retries=0, errors=0, diverted=0)
    recent = []
    versions = Counter()
    scope = "drill" if source == "drill" else "live"
    with database("gateway") as db:
        events = [
            dict(r)
            for r in db.execute(
                """SELECT * FROM events WHERE (app=? OR app='*')
                  AND (scope=? OR scope='all') ORDER BY rowid DESC LIMIT 30""",
                (app, scope),
            )
        ]
        rows = db.execute(
            """SELECT * FROM outcomes WHERE app=? AND source=? AND ts BETWEEN ? AND ?
                           AND (?=0 OR version=?) ORDER BY ts DESC""",
            (app, source, start, end, version, version),
        )
        for r in rows:
            origin, dest = r["origin"], r["destination"]
            bucket = series[int(r["ts"] // width) * width]
            attempts = json.loads(r["attempts"])
            versions[r["version"]] += 1
            summary["requests"] += 1
            stats[origin]["incoming"] += 1
            summary["retries"] += max(0, len(attempts) - 1)
            for attempt in attempts:
                zone = stats[attempt["idc"]]
                zone["attempts"] += 1
                if attempt["status"] != 200:
                    zone["errors"] += 1
                    summary["errors"] += 1
                    bucket["errors"] += 1
            if dest:
                stats[dest]["served"] += 1
                matrix[origin][dest] += 1
                latency[dest].append(r["latency"])
                bucket[dest] += 1
                if dest != origin:
                    summary["cross"] += 1
                if dest != origin or len(attempts) > 1:
                    stats[origin]["diverted"] += 1
                    summary["diverted"] += 1
            else:
                stats[origin]["failed"] += 1
                summary["failed"] += 1
                bucket["failed"] += 1
            if len(recent) < 20:
                recent.append(dict(r) | {"attempts": attempts})
    for z, values in latency.items():
        stats[z]["p99"] = sorted(values)[int(len(values) * 0.99)]
    return dict(
        window=max(1, end - start),
        summary=summary,
        zones=stats,
        matrix=matrix,
        recent=recent,
        events=events,
        series=[dict(ts=t, **series[t]) for t in sorted(series)],
        width=width,
        versions=versions,
    )
