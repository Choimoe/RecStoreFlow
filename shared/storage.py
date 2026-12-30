import fcntl
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(os.getenv("FLOW_DATA", "data"))
ROOT.mkdir(parents=True, exist_ok=True)


@contextmanager
def route_lock():
    with (ROOT / "route.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def database(name):
    conn = sqlite3.connect(ROOT / f"{name}.db", timeout=10)
    conn.row_factory = sqlite3.Row
    return conn
