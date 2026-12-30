"""CPU-only MF trainer for the local parameter backend."""

from shared import scheduler
from shared.http import call
from shared.ps_client import parameter_address

NAME = "local"


def train(token, options, lineage, rows):
    import numpy as np

    scheduler.running(token)
    rng = np.random.default_rng(options.seed)
    weights = rng.normal(0, options.init_std, (128, 8))
    if not rows:
        ids = rng.permutation(4096)

        def examples(ids):
            return [(i // 64, i % 64, int(i // 64 % 4 == i % 4)) for i in ids]

        rows = {"train": examples(ids[: options.samples]), "validation": examples(ids[-512:])}

    def evaluate(split):
        u, i, y = np.array(rows[split]).T
        logits = (weights[u] * weights[i + 64]).sum(axis=1)
        loss = np.mean(np.logaddexp(0, logits) - y * logits)
        return float(loss), float(np.mean((logits >= 0) == y))

    curve = [evaluate("train")[0]]
    train_array = np.array(rows["train"])
    for _ in range(options.epochs):
        order = rng.permutation(len(rows["train"]))
        for i in range(0, len(order), options.batch_size):
            u, v, y = train_array[order[i : i + options.batch_size]].T
            v += 64
            left, right = weights[u], weights[v]
            residual = (y - 1 / (1 + np.exp(-np.clip((left * right).sum(axis=1), -60, 60))))[:, None]
            gradient = np.zeros_like(weights)
            np.add.at(gradient, u, residual * right)
            np.add.at(gradient, v, residual * left)
            if options.clip_norm:
                gradient *= min(1, options.clip_norm / (np.linalg.norm(gradient) + 1e-12))
            weights += options.learning_rate * gradient
        curve.append(evaluate("train")[0])
        scheduler.poll(token, f"Epoch {len(curve) - 1} · loss={curve[-1]:.6f}")
    val, accuracy = evaluate("validation")
    snapshot = call(
        parameter_address(lineage["idc"]) + "/snapshot", dict(weights=weights.astype("float32").tolist())
    )
    return dict(snapshot, curve=curve, loss=curve[-1], validation=dict(val_loss=val, accuracy=accuracy))
