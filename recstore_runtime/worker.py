import hashlib
import json
import math
import socket
import sys
import time
from collections import defaultdict
from pathlib import Path

import torch
from torch.nn import functional

from recstore_runtime.schema import COUNT, TABLE, TrainingOptions, identity


def logits(client, users, items):
    keys, inverse = torch.unique(torch.cat([users, items + COUNT]), return_inverse=True)
    rows = client.pull(TABLE, keys).detach().requires_grad_(True)
    left, right = rows[inverse].chunk(2)
    return (left * right).sum(dim=1), keys, rows


def auc(scores, labels):
    positives = scores[labels == 1]
    negatives = scores[labels == 0].sort().values
    if not len(positives) or not len(negatives):
        return None
    lower = torch.searchsorted(negatives, positives)
    upper = torch.searchsorted(negatives, positives, right=True)
    return ((lower + upper).double().mean() / (2 * len(negatives))).item()


def train(client, options):
    from recstore.checkpoint import save_sparse_checkpoint

    data = Path("dataset.json")
    if data.exists():
        groups = json.loads(data.read_text())
        count = len(groups["train"])
        users, items, labels = torch.tensor(groups["train"] + groups["validation"]).T.contiguous()
        labels = labels.float()
        training = torch.arange(count)
        validation = torch.arange(count, len(labels))
    else:
        order = torch.randperm(COUNT * COUNT, generator=torch.Generator().manual_seed(options.seed))
        users, items = order // COUNT, order % COUNT
        labels = (users % 4 == items % 4).float()
        training = torch.arange(options.samples)
        validation = torch.arange(COUNT * COUNT - 512, COUNT * COUNT)
    step = 0
    curve = []

    def emit(**values):
        with Path("training.jsonl").open("a") as stream:
            print(json.dumps(dict(time=time.time(), step=step, **values), allow_nan=False), file=stream)

    @torch.no_grad()
    def evaluate(epoch):
        scores, _, _ = logits(client, users, items)
        loss = functional.binary_cross_entropy_with_logits(scores[training], labels[training]).item()
        if not torch.isfinite(scores).all():
            raise RuntimeError("Training diverged: non-finite scores")
        curve.append(loss)
        predictions, truth = scores[validation], labels[validation]
        metrics = {
            "val_loss": functional.binary_cross_entropy_with_logits(predictions, truth).item(),
            "auc": auc(predictions, truth),
            "accuracy": ((predictions >= 0) == truth.bool()).float().mean().item(),
        }
        emit(epoch=epoch, loss=loss, **metrics)
        return metrics

    evaluate(0)
    for epoch in range(1, options.epochs + 1):
        stats = defaultdict(float)
        batches = torch.randperm(len(training)).split(options.batch_size)
        for index, indices in enumerate(batches, 1):
            started = time.perf_counter()
            scores, keys, rows = logits(client, users[indices], items[indices])
            forward = time.perf_counter()
            objective = functional.binary_cross_entropy_with_logits(scores, labels[indices], reduction="sum")
            objective.backward()
            norm = torch.nn.utils.clip_grad_norm_(
                [rows], options.clip_norm or math.inf, error_if_nonfinite=True
            )
            backward = time.perf_counter()
            client.update(TABLE, keys, rows.grad.contiguous())
            ended = time.perf_counter()
            step += 1
            stats["batches"] += 1
            stats["examples"] += len(indices)
            stats["unique"] += len(keys)
            stats["duration"] += ended - started
            stats["forward_ms"] += (forward - started) * 1000
            stats["backward_ms"] += (backward - forward) * 1000
            stats["update_ms"] += (ended - backward) * 1000
            stats["gradient_norm"] += norm.item()
            stats["batch_loss"] += objective.item()
            for key, value in client.consume_perf_stats().items():
                stats[key] += value
            if stats["batches"] >= options.log_interval or index == len(batches):
                examples = stats.pop("examples")
                duration = stats.pop("duration")
                count = stats.pop("batches")
                emit(
                    epoch=epoch,
                    throughput=examples / duration,
                    step_ms=duration * 1000 / count,
                    batch_loss=stats.pop("batch_loss") / examples,
                    unique_ratio=stats.pop("unique") / (2 * examples),
                    **{key: value / count for key, value in stats.items()},
                )
                stats.clear()
        metrics = evaluate(epoch)
    started = time.perf_counter()
    lineage = Path("lineage.json")
    snapshot = save_sparse_checkpoint(
        client,
        Path.cwd() / "checkpoints",
        step=step,
        identity=identity(options.embedding_dim),
        extra={
            "training": options.model_dump(),
            "validation": metrics,
            "lineage": json.loads(lineage.read_text()) if lineage.exists() else {},
        },
    )
    emit(epoch=options.epochs, checkpoint_ms=(time.perf_counter() - started) * 1000)
    return {
        "before": curve[0],
        "after": curve[-1],
        "checkpoint": str(snapshot.directory),
        "epochs": options.epochs,
        "curve": curve,
        "validation": metrics,
        "config": options.model_dump(),
    }


def serve(client, descriptor, digest):
    with socket.socket(fileno=descriptor) as channel, channel.makefile("rb") as incoming:
        channel.sendall(json.dumps({"parameters": digest}).encode() + b"\n")
        for line in incoming:
            pairs = torch.tensor(json.loads(line), dtype=torch.int64)
            with torch.no_grad():
                scores, _, _ = logits(client, pairs[:, 0], pairs[:, 1])
                output = json.dumps({"scores": scores.sigmoid().tolist()}, allow_nan=False)
            channel.sendall(output.encode() + b"\n")


def main(mode, library, argument="6"):
    torch.classes.load_library(library)
    from recstore.KVClient import RecStoreClient

    options = TrainingOptions.model_validate_json(Path("options.json").read_text())
    torch.manual_seed(options.seed)
    client = RecStoreClient()
    client.init_data(
        name=TABLE,
        shape=(COUNT * 2, options.embedding_dim),
        dtype=torch.float32,
        initialize_values=mode == "train",
        init_func=lambda shape, dtype: torch.randn(shape, dtype=dtype) * options.init_std,
    )
    result = train(client, options) if mode == "train" else {}
    with torch.no_grad():
        users = torch.arange(COUNT).repeat_interleave(COUNT)
        items = torch.arange(COUNT).repeat(COUNT)
        scores, _, rows = logits(client, users, items)
        if not torch.isfinite(scores).all():
            raise RuntimeError("Non-finite predictions")
        result["parameters"] = hashlib.sha256(rows.contiguous().numpy().tobytes()).hexdigest()
        result["scores"] = scores.sigmoid().tolist()
    if mode == "listen":
        serve(client, int(argument), result["parameters"])
    else:
        Path("result.json").write_text(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main(*sys.argv[1:])
