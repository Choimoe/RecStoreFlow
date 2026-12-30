import json
import os
import socket
import subprocess
import time
from contextlib import contextmanager

from recstore_runtime.collector import observing, report_env
from recstore_runtime.schema import TrainingOptions, identity
from shared.settings import PROJECT

WORKER = PROJECT / "recstore_runtime" / "worker.py"


def free_ports():
    with socket.socket() as first, socket.socket() as second:
        for listener in (first, second):
            listener.bind(("127.0.0.1", 0))
        return [listener.getsockname()[1] for listener in (first, second)]


def configure(source, directory, checkpoint, options=None):
    if checkpoint:
        manifest = validate_checkpoint(checkpoint)
        options = TrainingOptions(**manifest.get("extra", {}).get("training", {}))
    options = options or TrainingOptions()
    (directory / "options.json").write_text(options.model_dump_json())
    config = json.loads((source / "recstore_config.json").read_text())
    servers = [{"host": "127.0.0.1", "port": port, "shard": shard} for shard, port in enumerate(free_ports())]
    cache = config["cache_ps"]
    cache.update(
        ps_type="GRPC",
        num_threads=options.ps_threads,
        servers=servers,
        num_shards=2,
        optimizer={"type": options.optimizer, "learning_rate": options.learning_rate},
    )
    cache.pop("checkpoint", None)
    if checkpoint:
        cache["checkpoint"] = {"restore_dir": str(checkpoint), "on_missing": "fail"}
    storage = cache["base_kv_config"]
    storage["capacity"] = 65536
    storage["value"]["path"] = str(directory / "kv" / "value")
    storage["value"]["dram_allocator"]["capacity_bytes"] = 67108864
    config["distributed_client"].update(servers=servers, num_shards=2)
    config["client"] = servers[0]
    path = directory / "config.json"
    path.write_text(json.dumps(config, indent=2))
    return path, servers


def ready(server):
    with socket.socket() as probe:
        probe.settimeout(0.2)
        return probe.connect_ex((server["host"], server["port"])) == 0


@contextmanager
def running_ps(binary, directory, config, servers, version=None):
    log = directory / "ps.log"
    env = os.environ.copy()
    env.update(report_env(directory, "ps", binary.parents[1]))
    env.pop("RECSTORE_CONFIG", None)
    with log.open("w") as output:
        process = subprocess.Popen(
            [binary, "-config_path", config, "-logtostderr=1"],
            cwd=directory,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 60
            while not all(ready(server) for server in servers):
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(f"PS startup failed: {log}")
                time.sleep(0.1)
            print(
                f"{directory.name} PS pid={process.pid} ports={[item['port'] for item in servers]}",
                flush=True,
            )
            mode = "serve" if version is not None else directory.name
            info = {
                "mode": mode,
                "name": f"V{version}" if version else directory.parent.name,
                "config": json.loads((directory / "options.json").read_text()),
                "report": (binary.parents[1] / "lib/libreport.so").is_file()
                and env["RECSTORE_REPORT_SINKS"] == "jsonl",
            }
            with observing(directory, info, process):
                yield process
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def worker_env(source, config, build):
    return dict(
        os.environ,
        **report_env(config.parent, "client", build),
        RECSTORE_CONFIG=str(config),
        OMP_NUM_THREADS="1",
        PYTHONPATH=os.pathsep.join(
            [str(PROJECT), str(source / "src/python/pytorch"), os.getenv("PYTHONPATH", "")]
        ),
    )


def validate_checkpoint(checkpoint):
    manifest = json.loads((checkpoint / "manifest.json").read_text())
    options = TrainingOptions(**manifest.get("extra", {}).get("training", {}))
    if manifest.get("identity") != identity(options.embedding_dim) or manifest.get("schema_version") != 1:
        raise RuntimeError("Incompatible MF checkpoint schema")
    expected = {f"recstore-shard-{index}.bin" for index in range(2)}
    if len(manifest["files"]) != 2 or {part["name"] for part in manifest["files"]} != expected:
        raise RuntimeError("Expected exactly two checkpoint shards")
    for part in manifest["files"]:
        size = (checkpoint / part["name"]).stat().st_size
        if size <= 0 or size != part["size"]:
            raise RuntimeError(f"Invalid checkpoint shard: {part}")
    return manifest
