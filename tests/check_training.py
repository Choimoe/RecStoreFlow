"""Run only against a disposable deployment. Creates data, trains and publishes."""

import sys
from uuid import uuid4

import requests

base = sys.argv[1].rstrip("/")
name = "bench-" + uuid4().hex[:8]


def post(path, body, status=200, **kwargs):
    r = requests.post(base + path, json=body, timeout=270, **kwargs)
    assert r.status_code == status, (path, r.status_code, r.text[:500])
    return r.json()


def get(path):
    r = requests.get(base + path, timeout=10)
    r.raise_for_status()
    return r.json()


native = get("/platform")["native"]
cfg = dict(
    name=name, appkey="recflow.train", params=dict(epochs=2, seed=55, embedding_dim=16 if native else 8)
)
first = post("/manage/configs", cfg)
cfg["params"]["epochs"] = 4
second = post("/manage/configs", cfg)
rollback = post("/manage/rollback", {"id": first["id"]})
assert rollback["revision"] == 3 and rollback["params"] == first["params"] and second["revision"] == 2
header = "user,item,label,split\n"
post("/manage/datasets", dict(name=name, content=header + "0,1,1,train\n0,1,1,validation"), 422)
post("/manage/datasets", dict(name=name, content=header + "64,1,1,train\n0,1,1,validation"), 422)


def upload(flip):
    content = header + "".join(
        f"{i // 16},{i % 16},{(i + flip) % 2},{'validation' if i >= 120 else 'train'}\n" for i in range(150)
    )
    return post("/manage/datasets", dict(name=name, content=content))


a, b = upload(0), upload(1)
assert a["digest"] != b["digest"] and b["revision"] == 2 and a["training"] == 120
assert post("/manage/read", {"id": a["id"]})["rows"]["train"][0] == [0, 0, 0]
if native:
    assert a["uri"].startswith("s3://")
body = {"dataset_id": a["id"], "config_id": first["id"]}
post("/flows/backup/run", body, 409, headers={"X-AppKey": "recflow.inference"})
one = post("/flows/backup/run", body)["result"]
two = post("/flows/backup/run", dict(body, dataset_id=b["id"]))["result"]
assert one["loss"] != two["loss"] and one["epochs"] == 2
version = one["version"]
info = next(v for v in get("/inspect/versions") if v["version"] == version)
assert info["training"]["lineage"]["dataset"]["digest"] == a["digest"]
assert info["training"]["lineage"]["preset"]["id"] == first["id"]
post("/flows/publish/run", dict(version=version, percent=100))
predictions = [post("/predict", dict(user=1, item=2, origin=z)) for z in ("idc-a", "idc-b", "idc-c")]
assert all(p["routing"]["idc"] == p["routing"]["origin"] for p in predictions)
assert len({p["probability"] for p in predictions}) == 1
print("PASS", name, a["uri"], one["loss"], two["loss"], version)
