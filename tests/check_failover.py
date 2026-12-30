"""Integration checks for a disposable deployment with two active model versions."""

import sys
import time
from collections import Counter
from uuid import uuid4

import requests

root = sys.argv[1]
client = requests.Session()
key = "dr." + uuid4().hex[:10]
client.put(root + "/applications/" + key, json={"title": "隔离演练", "workload": "online"}).raise_for_status()
client.headers.update({"X-AppKey": key})


def send(path, body, status=200):
    r = client.post(root + path, json=body, timeout=20)
    assert r.status_code == status, (path, r.text)
    return r.json()


def drill(origin="idc-b", user=1):
    return send("/dr/request", {"origin": origin, "user": user})["routing"]


def report(source="drill"):
    return client.get(root + "/dr/report", params={"source": source}).json()


def fault(mode, target="idc-b", **opts):
    send("/dr/fault", dict(target=target, mode=mode, **opts))


zones = ["idc-a", "idc-b", "idc-c"]
nodes = report()["targets"]
assert {n["idc"] for n in nodes if n["available"]} == set(zones)
assert len(nodes[0]["versions"]) >= 2
assert all(0 not in n["versions"] for n in nodes), "Training slot exposed as a serving version"
models = client.get(root + "/inspect/instances").json()
for v in nodes[0]["versions"]:
    assert all(v in n["versions"] for n in nodes)
    if models:
        digests = {m["parameters"] for m in models if m["version"] == v}
        assert len(digests) == 1
assert all(drill(z)["idc"] == z for z in zones)
versions = [drill(user=i)["version"] for i in range(8)]
assert len(set(versions)) == 2
fault("down")
moved = [drill(user=i) for i in range(8)]
assert all(r["idc"] != "idc-b" for r in moved)
assert versions == [r["version"] for r in moved]
assert send("/predict", dict(user=1, item=1, origin="idc-b"))["routing"]["idc"] == "idc-b"
assert report("live")["summary"]["requests"] == 1
fault("reset")
fault("down", next(n["instance"] for n in nodes if n["idc"] == "idc-b"))
assert drill()["idc"] != "idc-b"
fault("reset")
fault("error", percent=100)
assert drill()["attempts"] == 2
assert report()["summary"]["errors"] == 1
fault("delay", delay_ms=100)
assert drill()["attempts"] == 1
assert report()["recent"][0]["latency"] >= 100
fault("delay", delay_ms=1600)
assert drill()["attempts"] == 2
for z in zones:
    fault("down", z)
send("/dr/request", {}, 503)
assert report()["summary"]["failed"] == 1
fault("reset")
send("/dr/policy", {"scope": "drill", "weights": dict(zip(zones, (50, 50, 30)))}, 422)
send("/dr/policy", {"scope": "drill", "weights": dict(zip(zones, (0, 100, 0)))})
assert drill("idc-c")["idc"] == "idc-b"
assert report("live")["weights"]["idc-a"] == 60
send("/dr/policy", {"scope": "drill", "weights": dict(zip(zones, (60, 30, 10)))})
counts = Counter(drill(None)["idc"] for _ in range(250))
print("distribution", counts)
assert all(abs(counts[z] / 250 - p) < 0.15 for z, p in zip(zones, (0.6, 0.3, 0.1))) and len(counts) == 3
fault("down", duration=5)
time.sleep(8)
assert 0 < next(n for n in report()["targets"] if n["idc"] == "idc-b")["factor"] < 1
time.sleep(21)
assert drill()["idc"] == "idc-b"
summary = report()
assert sum(sum(m.values()) for m in summary["matrix"].values()) == summary["summary"]["requests"] - 1
assert any("回切完成" in e["message"] for e in summary["events"])
print("PASS", key, summary["summary"])
