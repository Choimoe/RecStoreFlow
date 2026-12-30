"""Run against a disposable deployment. Optional argument is a two-part HDFS fixture (README)."""
import base64
import io
import sys
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq
import requests

base = sys.argv[1].rstrip("/")
name = "import-" + uuid4().hex[:8]


def post(action, body, expected=200):
    res = requests.post(base + "/manage/" + action, json=body, timeout=230)
    assert res.status_code == expected, (res.status_code, res.text[:300])
    return res.json()


def upload(labels):
    buf = io.BytesIO()
    pq.write_table(pa.table({"item": [1, 2], "user": [0, 1], "label": labels,
                             "split": ["train", "validation"]}), buf)
    return dict(name=name, source="parquet", content=base64.b64encode(buf.getvalue()).decode())


original = upload([1, 0])
preview = post("preview", original)
assert preview["rows"] == {"train": [[0, 1, 1]], "validation": [[1, 2, 0]]}
post("preview", upload([None, 0]), 422)
post("preview", upload([0.5, 1]), 422)
post("preview", dict(original, content="AAAA"), 422)
post("datasets", dict(upload([0, 1]), preview_digest=preview["digest"]), 409)
record = post("datasets", dict(original, preview_digest=preview["digest"]))
assert record["revision"] == 1 and record["details"]["format"] == "parquet"
assert post("read", {"id": record["id"]})["rows"] == preview["rows"]
csv = dict(name=name, content="user,item,label\n0,1,1\n1,2,0\n")
assert post("preview", csv)["digest"] == preview["digest"]
assert post("datasets", csv)["revision"] == 2
print("PASS preview, validation, snapshot, stale preview, CSV compatibility", flush=True)

if len(sys.argv) > 2:
    req = dict(name=name, source="hdfs", path=sys.argv[2])
    for bad in ("../bad.csv", "file:///tmp/bad.csv", "hdfs://other.invalid/bad.csv", "/imports2/../bad"):
        post("preview", dict(req, path=bad), 422)
    preview = post("preview", req)
    assert preview["details"]["files"] == 2 and preview["details"]["format"] == "parquet"
    assert preview["training"] == 32 and preview["validation"] == 8
    assert preview["rows"]["validation"][0] == [1, 32, 0]
    record = post("datasets", dict(req, preview_digest=preview["digest"]))
    assert record["revision"] == 3 and record["digest"] == preview["digest"]
    result = requests.post(base + "/flows/backup/run",
                           json={"dataset_id": record["id"], "epochs": 1, "batch_size": 16}, timeout=180)
    assert result.ok, result.text[:300]
    trained = result.json()["result"]
    assert trained["lineage"]["dataset"]["digest"] == preview["digest"]
    print("PASS HDFS directory → Parquet → snapshot → training → model", trained["version"])
