"""Check discovery and workflow revisions on a disposable instance after demo.py."""

import sys
from uuid import uuid4

import requests


def check(base):
    def api(method, path, payload=None, status=200):
        response = requests.request(method, base + path, json=payload, timeout=270)
        assert response.status_code == status, (path, response.status_code, response.text[:300])
        return response.json()

    services = {s["name"]: s for s in api("GET", "/services")}
    assert len(services) == 9 and all(s["healthy"] for s in services.values())
    target = api("GET", "/resolve/training")
    try:
        api("PUT", "/services/training?enabled=false")
        api("GET", "/resolve/training", status=503)
        assert requests.get(target["address"] + "/health", timeout=3).json()["name"] == "training"
    finally:
        api("PUT", "/services/training?enabled=true")
    assert api("GET", "/resolve/training") == target

    routes = api("GET", "/inspect/routes")
    assert routes, "Run demo.py before checking model preload"
    model = {"version": routes[0]["baseline"]}
    flow = "/flows/preload-" + uuid4().hex[:8]
    steps = ["archive.load", "inference.restore", "inference.check"]
    assert api("PUT", flow, {"steps": steps})["revision"] == 1
    assert api("PUT", flow, {"steps": steps[-1:]})["revision"] == 2
    api("PUT", flow, {"steps": ["archive.unknown"]}, status=422)
    first = api("POST", flow + "/run?revision=1", model)
    latest = api("POST", flow + "/run", model)
    assert first["revision"] == 1 and latest["revision"] == 2
    runs = {row["id"]: row for row in api("GET", "/runs")}
    for result, expected in ((first, steps), (latest, steps[-1:])):
        run = runs[result["run"]]
        assert run["status"] == "completed"
        assert [step["step"] for step in run["trace"]] == expected
    assert api("GET", "/inspect/routes") == routes
    print("PASS service discovery, dynamic deployment, revision selection and model preload")


if __name__ == "__main__":
    check(sys.argv[1].rstrip("/"))
