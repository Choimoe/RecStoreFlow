import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from native_schema import COUNT, TrainingOptions, identity
from observe import observing, report_env

PROJECT = Path(__file__).resolve().parent
WORKER = PROJECT / "native_worker.py"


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
    servers = [{"host": "127.0.0.1", "port": port, "shard": shard}
               for shard, port in enumerate(free_ports())]
    cache = config["cache_ps"]
    cache.update(ps_type="GRPC", num_threads=options.ps_threads, servers=servers, num_shards=2,
                 optimizer={"type": options.optimizer, "learning_rate": options.learning_rate})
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
        process = subprocess.Popen([binary, "-config_path", config, "-logtostderr=1"],
                                   cwd=directory, env=env, stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 60
            while not all(ready(server) for server in servers):
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(f"PS startup failed: {log}")
                time.sleep(0.1)
            print(f"{directory.name} PS pid={process.pid} ports={[item['port'] for item in servers]}", flush=True)
            mode = "serve" if version is not None else directory.name
            info = {"mode": mode, "name": f"V{version}" if version else directory.parent.name,
                    "config": json.loads((directory / "options.json").read_text()),
                    "report": (binary.parents[1] / "lib/libreport.so").is_file()
                    and env["RECSTORE_REPORT_SINKS"] == "jsonl"}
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
    return dict(os.environ, **report_env(config.parent, "client", build), RECSTORE_CONFIG=str(config), OMP_NUM_THREADS="1",
                PYTHONPATH=os.pathsep.join([str(source / "src/python/pytorch"), os.getenv("PYTHONPATH", "")]))


def phase(source, build, root, mode, checkpoint=None, options=None):
    directory = root / mode
    directory.mkdir()
    config, servers = configure(source, directory, checkpoint, options)
    env = worker_env(source, config, build)
    worker_log = directory / "worker.log"
    with running_ps(build / "bin/ps_server", directory, config, servers) as process:
        with worker_log.open("w") as output:
            result = subprocess.run([sys.executable, WORKER, mode, build / "lib/lib_recstore_ops.so"],
                                    cwd=directory, env=env, stdout=output, stderr=subprocess.STDOUT,
                                    timeout=180)
        if result.returncode:
            raise RuntimeError(f"Worker failed: {worker_log}")
        if process.poll() is not None:
            raise RuntimeError(f"Unexpected PS exit: {directory / 'ps.log'}")
    return json.loads((directory / "result.json").read_text())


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


def main():
    parser = argparse.ArgumentParser(description="Train and restore a two-shard RecStore model")
    parser.add_argument("--source", type=Path, default=os.getenv("RECSTORE_ROOT"))
    parser.add_argument("--build", type=Path, default=os.getenv("RECSTORE_BUILD"))
    parser.add_argument("--output", type=Path, default=PROJECT / "data/native")
    parser.add_argument("--restore", type=Path, help="Restore an existing MF checkpoint without training")
    parser.add_argument("--user", type=int, default=0)
    parser.add_argument("--item", type=int, default=4)
    args = parser.parse_args()
    if not (0 <= args.user < COUNT and 0 <= args.item < COUNT):
        parser.error(f"User and item IDs must be in [0, {COUNT - 1}]")
    if not args.source:
        parser.error("Specify --source or RECSTORE_ROOT")
    source = args.source.resolve()
    build = (args.build or source / "build").resolve()
    for path in [source / "recstore_config.json", build / "bin/ps_server", build / "lib/lib_recstore_ops.so"]:
        if not path.is_file():
            parser.error(f"Missing {path}")
    args.output.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="mf-", dir=args.output.resolve()))
    print(f"Run: {root}", flush=True)
    if args.restore:
        checkpoint = args.restore.resolve()
    else:
        train = phase(source, build, root, "train")
        if not train["after"] < train["before"]:
            raise RuntimeError("Default training smoke check failed: loss did not decrease")
        checkpoint = Path(train["checkpoint"])
        print(f"Training loss: {train['before']:.6f} -> {train['after']:.6f}; checkpoint: {checkpoint}", flush=True)
    manifest = validate_checkpoint(checkpoint)
    restored = phase(source, build, root, "serve", checkpoint)
    probability = restored["scores"][args.user * COUNT + args.item]
    print(f"Prediction: user={args.user} item={args.item} probability={probability:.8f}")
    if args.restore:
        return
    error = max(abs(left - right) for left, right in zip(train["scores"], restored["scores"], strict=True))
    if train["parameters"] != restored["parameters"] or error != 0:
        raise RuntimeError(f"Restored state mismatch: prediction error {error}")
    report = {"source": str(source), "build": str(build), "step": manifest["step"],
              "shards": manifest["files"], "loss_before": train["before"], "loss_after": train["after"],
              "parameters_sha256": restored["parameters"], "predictions": len(restored["scores"]),
              "max_abs_error": error, "checkpoint": str(checkpoint)}
    (root / "report.json").write_text(json.dumps(report, indent=2))
    print(f"PASS: identical parameters, {len(restored['scores'])} predictions, max_abs_error={error}")


if __name__ == "__main__":
    main()
