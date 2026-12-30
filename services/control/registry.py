import requests
from fastapi import APIRouter, HTTPException

from shared import telemetry
from shared.settings import PORTS
from shared.storage import database

router = APIRouter()
with database("control") as conn:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS services(name TEXT PRIMARY KEY, address TEXT, enabled INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS replicas(name TEXT, instance TEXT, idc TEXT, env TEXT,
            address TEXT UNIQUE, enabled INTEGER DEFAULT 1, PRIMARY KEY(name, instance));
    """)


@router.post("/register/{name}")
def register(name: str, port: int | None = None):
    if name not in PORTS or name == "control":
        raise HTTPException(404, "Unknown service")
    if port is not None and not 1024 <= port <= 65535:
        raise HTTPException(422, "Invalid local port")
    address = f"http://127.0.0.1:{port or PORTS[name]}"
    try:
        info = requests.get(address + "/health", timeout=1).json()
        if info["name"] != name or not all(isinstance(info[k], str) for k in ("idc", "env", "instance")):
            raise ValueError()
    except (requests.RequestException, ValueError, TypeError, KeyError):
        raise HTTPException(409, "无法确认实例身份")
    with database("control") as conn:
        conn.execute("INSERT OR IGNORE INTO services VALUES (?,?,1)", (name, address))
        conn.execute(
            "INSERT OR REPLACE INTO replicas VALUES (?,?,?,?,?,1)",
            (name, info["instance"], info["idc"], info["env"], address),
        )
    return {**info, "address": address}


@router.get("/services")
def services():
    with database("control") as conn:
        rows = [dict(row) for row in conn.execute("SELECT * FROM services")]
        replicas = [dict(row) for row in conn.execute("SELECT * FROM replicas ORDER BY rowid")]
    for row in rows:
        row["instances"] = [r for r in replicas if r["name"] == row["name"]]
        for r in row["instances"]:
            try:
                info = requests.get(r["address"] + "/health", timeout=1).json()
                r["healthy"] = info["name"] == row["name"] and info["instance"] == r["instance"]
                r["dropped"] = info.get("dropped", 0)
            except (requests.RequestException, ValueError, KeyError, TypeError):
                r["healthy"] = False
        row["healthy"] = any(r["enabled"] and r["healthy"] for r in row["instances"])
    return rows


@router.put("/services/{name}/{instance}")
def toggle_replica(name: str, instance: str, enabled: bool):
    with database("control") as conn:
        if not conn.execute(
            "UPDATE replicas SET enabled=? WHERE name=? AND instance=?", (enabled, name, instance)
        ).rowcount:
            raise HTTPException(404, "Unknown instance")
    return {"enabled": enabled}


@router.put("/services/{name}")
def toggle(name: str, enabled: bool):
    with database("control") as conn:
        if not conn.execute("UPDATE services SET enabled=? WHERE name=?", (enabled, name)).rowcount:
            raise HTTPException(404, "Unknown service")
    return {"enabled": enabled}


@router.get("/resolve/{name}")
def resolve(name: str, idc: str | None = None):
    with database("control") as conn:
        row = conn.execute(
            "SELECT r.address FROM replicas r JOIN services s ON r.name=s.name WHERE r.name=? AND s.enabled=1 AND r.enabled=1 AND (? IS NULL OR (r.idc=? AND r.env=?)) ORDER BY r.address=s.address DESC,r.rowid",
            (name, idc, idc, telemetry.ENV),
        ).fetchone()
    if not row:
        raise HTTPException(503, f"服务 {name} 未注册或已下线，请在微服务管理中检查状态")
    return dict(row)
