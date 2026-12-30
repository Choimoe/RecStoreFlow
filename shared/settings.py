import os
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
PORT_OFFSET = int(os.getenv("FLOW_PORT_OFFSET", "0"))
if not 0 <= PORT_OFFSET <= 46825:
    raise ValueError("FLOW_PORT_OFFSET must be between 0 and 46825")
PORTS = {
    "control": 8710,
    "parameter": 8711,
    "archive": 8712,
    "experiment": 8713,
    "observability": 8714,
    "gateway": 8715,
    "training": 8716,
    "inference": 8717,
    "configuration": 8718,
    "dataset": 8719,
}
PORTS = {name: port + PORT_OFFSET for name, port in PORTS.items()}
CONTROL = f"http://127.0.0.1:{PORTS['control']}"
MINIO_PORT = 18710 + PORT_OFFSET
