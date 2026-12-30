"""Lifecycle of the single replica for each (site, immutable version)."""

from threading import Lock

from fastapi import HTTPException

from shared import scheduler, telemetry
from shared.http import call
from shared.settings import PORTS
from shared.storage import route_lock

lock = Lock()
deployments = {}
pending = set()


def deploy(body, version, load, healthy, remove):
    with lock:
        if version in pending:
            raise HTTPException(409, "副本正在启动")
        if version in deployments:
            if healthy():
                if body.get("parent"):
                    raise HTTPException(409, "目标机房已有该版本，请选择其他机房或版本")
                return {"restored": version}
            remove()
            scheduler.finish(deployments.pop(version), "failed", "旧副本失效")
        pending.add(version)
    try:
        token, _ = scheduler.submit(
            "inference", body, dict(version=version, parameters=body.get("parameters")), version
        )
        try:
            pids, directory = load()
            with lock:
                try:
                    scheduler.running(
                        token,
                        pids,
                        directory,
                        dict(version=version, instance=telemetry.instance("inference")),
                    )
                except Exception:
                    remove()
                    raise
                deployments[version] = token
        except Exception as exc:
            scheduler.finish(token, "failed", str(exc))
            raise
    finally:
        with lock:
            pending.discard(version)
    return {"restored": version}


def unload(version, remove, task):
    with route_lock(), lock:
        if task and deployments.get(version) != task:
            raise HTTPException(409, "实验与当前副本不一致")
        current = call(f"http://127.0.0.1:{PORTS['experiment']}/active")
        if version in current["versions"]:
            raise HTTPException(409, "请先将线上流量切换到其他版本")
        if version in pending:
            raise HTTPException(409, "副本正在启动")
        remove()
        if version in deployments:
            scheduler.finish(deployments.pop(version), "stopped", "已卸载推理副本")
    return {"unloaded": version}
