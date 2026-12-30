from typing import Literal

from pydantic import BaseModel, Field, model_validator

TABLE = "mf_embedding"
COUNT = 64
DIM = 16


class TrainingOptions(BaseModel):
    epochs: int = Field(default=6, ge=1, le=100)
    batch_size: int = Field(default=64, ge=8, le=512)
    learning_rate: float = Field(default=0.1, ge=0.00001, le=1)
    optimizer: Literal["SGD", "RowWiseAdagrad", "AdamW"] = "SGD"
    embedding_dim: Literal[8, 16, 32, 64, 128] = DIM
    init_std: float = Field(default=0.2, ge=0.001, le=1)
    seed: int = Field(default=42, ge=0, le=2147483647)
    samples: int = Field(default=2048, ge=128, le=3584)
    clip_norm: float = Field(default=0, ge=0, le=1000)
    ps_threads: int = Field(default=4, ge=1, le=16)
    log_interval: int = Field(default=10, ge=1, le=1000)

    @model_validator(mode="after")
    def check_size(self):
        if self.epochs * ((self.samples + self.batch_size - 1) // self.batch_size) > 10000:
            raise ValueError("单次训练最多 10000 步，请减少轮数或增加 Batch Size")
        return self


def identity(dim):
    return {
        "schema_version": 1,
        "ps_type": "GRPC",
        "tables": [{"name": TABLE, "num_embeddings": COUNT * 2, "embedding_dim": dim}],
    }
