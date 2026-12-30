import requests

from common import CONTROL, PORTS


def request(method, path, data=None, port=PORTS["control"]):
    response = requests.request(method, f"http://127.0.0.1:{port}{path}", json=data, timeout=270)
    if not response.ok:
        raise RuntimeError(response.text)
    return response.json()


def run(flow, **inputs):
    result = request("POST", f"/flows/{flow}/run", inputs)["result"]
    print(flow, result)
    return result


if __name__ == "__main__":
    baseline = run("backup", epochs=1)["version"]
    run("publish", version=baseline, percent=100)
    candidate = run("backup", epochs=12)["version"]
    run("publish", version=candidate, percent=50)
    assignments = set()
    for user in range(4):
        inputs = {"user": user, "item": 4}
        prediction = request("POST", "/predict", inputs, PORTS["experiment"])
        repeat = request("POST", "/predict", inputs, PORTS["experiment"])
        assert all(prediction[key] == repeat[key] for key in ("route", "version", "probability"))
        assignments.add(prediction["version"])
        print(user, prediction)
    assert assignments == {baseline, candidate}
    metrics = run("evaluate")["metrics"]
    assert {row["version"] for row in metrics} == {baseline, candidate}
    print(request("PUT", "/flows/rollback", {"steps": ["archive.load", "parameter.restore",
                                                        "experiment.route"]}))
    run("rollback", version=baseline, percent=100)
    assert request("GET", "/current", port=PORTS["experiment"])["baseline"] == baseline
    print("PASS", CONTROL + "/runs")
