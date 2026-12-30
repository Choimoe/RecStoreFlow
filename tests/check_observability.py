"""Run against an isolated RecStoreFlow instance. Writes a test application and metrics."""

import sys
import time
from uuid import uuid4

import requests

control, receiver = sys.argv[1:3]
appkey = "test." + uuid4().hex[:12]


def request(base, path, method="GET", expected=200, **kwargs):
    result = requests.request(method, base + path, timeout=10, **kwargs)
    assert result.status_code == expected, (path, result.status_code, result.text[:400])
    return result.json()


def wait(path, params, valid):
    for _ in range(40):
        result = request(receiver, path, params=params)
        if valid(result):
            return result
        time.sleep(0.25)
    raise AssertionError((path, params, result))


app = {"title": "测试应用", "workload": "offline"}
request(control, "/applications/" + appkey, "PUT", json=app)
request(control, "/applications/" + appkey, "PUT", json=dict(app, title="改名"))
request(control, "/applications/" + appkey, "PUT", 409, json=dict(app, workload="online"))
tags = dict(appkey=appkey, service="ps", instance="one", idc="a", env="test", job="bench")
request(control, "/sources/" + appkey, "PUT", json=tags)
native = dict(
    table_name="latency",
    unique_id="Get",
    metric_name="latency_us",
    metric_value=12,
    timestamp_us=time.time_ns() // 1000,
    source="ps",
)
request(receiver, "/report/" + appkey, "POST", json=native)
request(receiver, "/report", "POST", json=native)
request(receiver, "/report/unknown", "POST", 404, json=native)
request(
    receiver, "/v1/metrics", "POST", 422, json={**tags, "appkey": "not.registered", "name": "x", "value": 1}
)
rows = [
    dict(
        tags,
        name="POST /get",
        kind="request",
        status=500 if i % 100 == 0 else 200,
        value=i,
        instance="one" if i < 1001 else "two",
        idc="a" if i < 1001 else "b",
    )
    for i in range(1, 1002)
]
request(receiver, "/v1/metrics/batch", "POST", json=rows)
request(control, "/predict", "POST", 422, headers={"X-AppKey": appkey}, json={})
result = wait("/v1/quality", {"appkey": appkey, "service": "ps"}, lambda r: r["summary"]["samples"] == 1001)
summary = result["summary"]
assert summary["failures"] == 10 and summary["mean"] == 501, summary
assert summary["p99"] == 991 and summary["p999"] == 1000, summary
assert len(result["details"]) == 2
assert request(receiver, "/v1/quality", params={"appkey": appkey, "idc": "b"})["summary"]["samples"] == 1
wait("/v1/quality", {"appkey": appkey, "service": "experiment"}, lambda r: r["summary"].get("failures") == 1)
series = wait("/v1/metrics/query", dict(tags, name="ps.latency.Get.latency_us"), lambda r: r["points"])
assert series["points"][0]["mean"] == 12
assert not request(receiver, "/v1/metrics/catalog", params={"appkey": appkey, "job": "other"})
print("PASS", request(receiver, "/healthz"))
