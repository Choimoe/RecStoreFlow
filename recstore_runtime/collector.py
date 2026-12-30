import argparse
import fcntl
import json
import logging
import math
import os
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

import psutil

from shared import telemetry


def write_json(path, record):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, allow_nan=False))
    temporary.replace(path)


def report_env(directory, role, build):
    library = build / "lib/libreport.so"
    return {
        "RECSTORE_REPORT_SINKS": "jsonl" if os.getenv("FLOW_REPORT", "1") != "0" else "none",
        "RECSTORE_REPORT_JSONL_PATH": str(directory / f"{role}.jsonl"),
        "RECSTORE_REPORT_FLUSH_EVERY_N": "1",
        "RECSTORE_REPORT_LIBRARY": str(library),
    }


class Collector:
    def __init__(self, directory, sources, info, process=None):
        self.directory = directory
        self.sources = sources
        self.info = dict(
            info,
            idc=telemetry.IDC,
            instance=telemetry.instance("parameter"),
            started=time.time(),
            status="running",
            rejected=0,
            pid=os.getpid(),
        )
        self.process = psutil.Process(process.pid) if process else None
        if self.process:
            self.process.cpu_percent()
            self.info["ps_pid"] = process.pid
        self.exporter = None
        if process and os.getenv("FLOW_OBSERVABILITY"):
            fallback = telemetry.ONLINE if info["mode"] == "serve" else telemetry.TRAIN
            appkey = (telemetry.context.get() or {}).get("appkey", fallback)
            self.exporter = telemetry.Metrics(appkey, "parameter", job=info["name"])
            role = "training" if info["mode"] == "train" else "inference"
            owner = (
                "training-01"
                if role == "training"
                else telemetry.instance("parameter").replace("parameter-", "inference-", 1)
            )
            self.client_exporter = telemetry.Metrics(appkey, role, job=info["name"], instance=owner)
            self.training_offset = 0
        self.offsets = {}
        self.labels = set()
        self.width = 100 if info["mode"] == "train" else 1000
        self.store = directory / "observations.db"
        with closing(sqlite3.connect(self.store)) as conn:
            conn.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE buckets(
                  stamp INTEGER, role TEXT, category TEXT, stage TEXT, metric TEXT,
                  samples INTEGER, total REAL, low REAL, high REAL
                );
                CREATE INDEX samples_time ON buckets(stamp);
            """)
        self.save()

    def save(self):
        write_json(self.directory / "observation.json", self.info)

    def add(self, groups, timestamp, label, value):
        if not math.isfinite(value) or abs(value) > 1e100 or not 0 < timestamp < 10**17:
            raise ValueError("Invalid sample")
        if len(self.labels) >= 1024 and label not in self.labels:
            raise ValueError("Excessive cardinality")
        self.labels.add(label)
        key = (timestamp // (1000 * self.width) * self.width, *label)
        stats = groups.setdefault(key, [0, 0.0, value, value])
        stats[0] += 1
        stats[1] += value
        stats[2] = min(stats[2], value)
        stats[3] = max(stats[3], value)

    def ingest(self, groups, role, path, final):
        if not path.is_file():
            return False
        training = []
        with path.open("r+b" if self.process else "rb") as stream:
            stat = os.fstat(stream.fileno())
            inode, offset = self.offsets.get(role, (stat.st_ino, 0))
            if inode != stat.st_ino or offset > stat.st_size:
                offset = 0
            stream.seek(offset)
            for index in range(20000):
                line = stream.readline()
                if not line or not final and not line.endswith(b"\n"):
                    break
                offset += len(line)
                try:
                    event = json.loads(line)
                    if role == "training":
                        if (
                            not isinstance(event, dict)
                            or type(event.get("step")) is not int
                            or event["step"] < 0
                        ):
                            raise ValueError("Training point requires an integer step")
                        values = {
                            name: value
                            for name, value in event.items()
                            if len(name) <= 80
                            and type(value) in (int, float)
                            and math.isfinite(value)
                            and abs(value) <= 1e100
                        }
                        if "step" not in values or len(values) < 2 or len(values) > 128:
                            raise ValueError("Invalid training point")
                        values.setdefault("epoch", values["step"])
                        training.append(json.dumps(values) + "\n")
                        continue
                    category = str(event["table_name"])[:96]
                    parts = str(event["unique_id"]).split("|")
                    stage = parts[-1] if "flame" in category else parts[0]
                    if stage.isdecimal():
                        stage = category
                    label = role, category, stage[:128], str(event["metric_name"])[:96]
                    self.add(groups, int(event["timestamp_us"]), label, float(event["metric_value"]))
                    if self.exporter:
                        fields = telemetry.native_fields(dict(event, source=role))
                        (self.exporter if role == "ps" else self.client_exporter).record(**fields)
                except (TypeError, ValueError, KeyError, OverflowError):
                    self.info["rejected"] += 1
            if training:
                with (self.directory / "training.jsonl").open("a") as output:
                    output.writelines(training)
            if self.process and offset >= 8388608:
                fcntl.flock(stream, fcntl.LOCK_EX)
                if os.fstat(stream.fileno()).st_size == offset:
                    stream.truncate(0)
                    offset = 0
            self.offsets[role] = stat.st_ino, offset
            return offset < stat.st_size and index == 19999

    def stream_training(self):
        path = self.directory / "training.jsonl"
        if not path.is_file():
            return
        with path.open("rb") as file:
            file.seek(self.training_offset)
            for line in file:
                if not line.endswith(b"\n"):
                    break
                self.training_offset += len(line)
                try:
                    point = json.loads(line)
                    stamp = int(point.pop("time") * 1000000)
                    for key, value in point.items():
                        if type(value) in (int, float) and math.isfinite(value):
                            self.client_exporter.gauge(
                                "train." + key, value, stamp=stamp, unit="ms" if key.endswith("_ms") else ""
                            )
                except (ValueError, KeyError, TypeError, OverflowError):
                    self.info["rejected"] += 1

    def collect(self, final=False):
        if self.exporter:
            self.stream_training()
        groups = {}
        pending = False
        for role, path in self.sources.items():
            pending |= self.ingest(groups, role, path, final)
        if self.process and not final:
            try:
                values = {
                    "rss_mib": self.process.memory_info().rss / 1048576,
                    "cpu_percent": self.process.cpu_percent(),
                    "threads": self.process.num_threads(),
                }
                for metric, value in values.items():
                    if self.exporter:
                        self.exporter.gauge("ps.process." + metric, value)
                    self.add(groups, time.time_ns() // 1000, ("ps", "process", "ps_server", metric), value)
            except psutil.Error:
                pass
        if groups:
            with closing(sqlite3.connect(self.store)) as conn, conn:
                conn.executemany(
                    "INSERT INTO buckets VALUES(?,?,?,?,?,?,?,?,?)",
                    [(*key, *stats) for key, stats in groups.items()],
                )
                if self.info["mode"] == "serve":
                    conn.execute("DELETE FROM buckets WHERE stamp<?", (int(time.time() - 86400) * 1000,))
        if groups or "training" in self.sources:
            self.save()
        return pending

    def follow(self, stop):
        try:
            while not stop.is_set():
                if not self.collect():
                    stop.wait(0.5 if self.width == 100 else 1)
            while self.collect(final=True):
                pass
        except Exception:
            logging.exception("Observation collector stopped")
            self.info["collector_error"] = True


@contextmanager
def observing(directory, info, process):
    collector = Collector(
        directory, {role: directory / f"{role}.jsonl" for role in ("ps", "client")}, info, process
    )
    stop = threading.Event()
    thread = threading.Thread(target=collector.follow, args=(stop,), daemon=True)
    thread.start()
    status = "failed"
    try:
        yield
        status = "completed"
    finally:
        stop.set()
        thread.join()
        collector.info.update(status=status, ended=time.time())
        collector.save()


def main():
    parser = argparse.ArgumentParser(description="Read existing RecStore JSONL reports into RecStoreFlow")
    parser.add_argument("--name", required=True)
    parser.add_argument("--ps", type=Path)
    parser.add_argument("--client", type=Path)
    parser.add_argument("--training", type=Path, help="Numeric JSONL training points with a step field")
    parser.add_argument("--follow", action="store_true")
    parser.add_argument("--root", type=Path, default=os.getenv("FLOW_DATA", "data/platform"))
    args = parser.parse_args()
    sources = {
        role: path
        for role, path in (("ps", args.ps), ("client", args.client), ("training", args.training))
        if path
    }
    if not sources or not all(path.is_file() for path in sources.values()):
        parser.error("Provide readable --training, --client or --ps report files")
    directory = args.root / "imports" / uuid4().hex
    directory.mkdir(parents=True)
    collector = Collector(
        directory,
        sources,
        {"mode": "external", "name": args.name[:80], "has_training": bool(args.training), "config": {}},
    )
    print(directory, flush=True)
    try:
        while collector.collect(final=not args.follow) or args.follow:
            if args.follow:
                time.sleep(0.25)
    except KeyboardInterrupt:
        pass
    collector.info.update(status="completed", ended=time.time())
    collector.save()
    print(f"Series: {len(collector.labels)}, rejected: {collector.info['rejected']}")


if __name__ == "__main__":
    main()
