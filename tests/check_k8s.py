"""Run against a disposable cluster. Creates versions and changes traffic."""

import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

base = sys.argv[1].rstrip("/")
tasks = "/k8s/experiments"
queues = "/k8s/queues"


def request(path, body=None, method=None, expected=200):
    r = requests.request(method or ("GET" if body is None else "POST"), base + path, json=body, timeout=260)
    assert r.status_code == expected, (path, r.status_code, r.text[:400])
    return r.json()


def capacity(name):
    return next(q for q in request(queues) if q["name"] == name)


def find(name, status):
    for _ in range(160):
        rows = request(tasks + "?queue=" + name + "&status=" + status)
        if rows:
            return rows[0]
        time.sleep(0.1)
    raise AssertionError((name, status))


def action(row, op, body=None, expected=200):
    return request(tasks + "/" + row["id"] + "/" + op, body or {}, expected=expected)


sh = "sh-recstore-training"
bj = "bj-recstore-inference"
gz = "gz-recstore-inference"
assert len(request(queues)) == 6
opts = dict(epochs=1, creator="alice", training_queue=sh)
request("/flows/backup/run", opts | dict(training_queue=bj), expected=422)
request("/flows/backup/run", opts | dict(training_gpu=500), expected=422)
job = request("/flows/backup/run", opts)["result"]
a = find(sh, "completed")
assert a["id"] == job["training"] and a["name"].startswith(f"recstoreflow-training-mf-v{job['version']}-")
detail = request(tasks + "/" + a["id"])
assert detail["samples"] and detail["events"] and detail["output"]["checkpoint"]
second = action(a, "clone", dict(creator="bob"))["result"]
assert find(sh, "completed")["parent"] == a["id"]
assert capacity(sh)["scheduled"]["gpu"] == 0


def publish(job, expected=200):
    return request(
        "/flows/publish/run",
        dict(version=job["version"], percent=100, inference_queue=bj, inference_cpu=3),
        expected=expected,
    )


publish(job)
live = find(bj, "running")
action(live, "stop", expected=409)
publish(job)
assert capacity(bj)["scheduled"]["cpu"] == 3
action(live, "clone", dict(queue=gz))
copy = find(gz, "running")
assert copy["parent"] == live["id"]
request(queues + "/" + bj, dict(cpu=2, memory=8, gpu=1), "PUT", 409)
request(queues + "/" + bj, dict(cpu=3, memory=8, gpu=1), "PUT")
with ThreadPoolExecutor(1) as pool:
    future = pool.submit(publish, second, 409)
    queued = find(bj, "queued")
    assert capacity(bj)["waiting"] == 1
    action(queued, "stop")
    future.result()
    assert request("/predict", dict(user=1, item=2))["version"] == job["version"]
    resumed = pool.submit(action, queued, "resume")
    assert find(bj, "queued")["parent"] == queued["id"]
    request(queues + "/" + bj, dict(cpu=16, memory=64, gpu=4), "PUT")
    resumed.result()
    assert capacity(bj)["scheduled"]["cpu"] == 6
publish(second)
action(live, "stop")
action(copy, "stop")
assert capacity(gz)["scheduled"]["cpu"] == 0
assert request("/predict", dict(user=1, item=2))["version"] == second["version"]
assert all(a["tenant"] == "recstore-inference" for a in request(tasks + "?tenant=recstore-inference"))
if request("/platform")["native"]:
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(request, "/flows/backup/run", opts, None, 409)
        train = find(sh, "running")
        action(train, "stop")
        future.result()
        assert capacity(sh)["scheduled"]["cpu"] == 0
        action(train, "resume")
        assert find(sh, "completed")["parent"] == train["id"]
print("PASS queue quotas, clone, cancellation, resume, active traffic protection, prediction")
