import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from recstore_runtime.processes import WORKER, configure, running_ps, validate_checkpoint, worker_env
from recstore_runtime.schema import COUNT
from shared.settings import PROJECT


def phase(source, build, root, mode, checkpoint=None, options=None):
    directory = root / mode
    directory.mkdir()
    config, servers = configure(source, directory, checkpoint, options)
    env = worker_env(source, config, build)
    worker_log = directory / "worker.log"
    with running_ps(build / "bin/ps_server", directory, config, servers) as process:
        with worker_log.open("w") as output:
            result = subprocess.run(
                [sys.executable, WORKER, mode, build / "lib/lib_recstore_ops.so"],
                cwd=directory,
                env=env,
                stdout=output,
                stderr=subprocess.STDOUT,
                timeout=180,
            )
        if result.returncode:
            raise RuntimeError(f"Worker failed: {worker_log}")
        if process.poll() is not None:
            raise RuntimeError(f"Unexpected PS exit: {directory / 'ps.log'}")
    return json.loads((directory / "result.json").read_text())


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
        print(
            f"Training loss: {train['before']:.6f} -> {train['after']:.6f}; checkpoint: {checkpoint}",
            flush=True,
        )
    manifest = validate_checkpoint(checkpoint)
    restored = phase(source, build, root, "serve", checkpoint)
    probability = restored["scores"][args.user * COUNT + args.item]
    print(f"Prediction: user={args.user} item={args.item} probability={probability:.8f}")
    if args.restore:
        return
    error = max(abs(left - right) for left, right in zip(train["scores"], restored["scores"], strict=True))
    if train["parameters"] != restored["parameters"] or error != 0:
        raise RuntimeError(f"Restored state mismatch: prediction error {error}")
    report = {
        "source": str(source),
        "build": str(build),
        "step": manifest["step"],
        "shards": manifest["files"],
        "loss_before": train["before"],
        "loss_after": train["after"],
        "parameters_sha256": restored["parameters"],
        "predictions": len(restored["scores"]),
        "max_abs_error": error,
        "checkpoint": str(checkpoint),
    }
    (root / "report.json").write_text(json.dumps(report, indent=2))
    print(f"PASS: identical parameters, {len(restored['scores'])} predictions, max_abs_error={error}")


if __name__ == "__main__":
    main()
