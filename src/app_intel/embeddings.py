"""Text embeddings for semantic search. The real model runs locally; tests inject a fake."""

from functools import lru_cache
from typing import Protocol

EMBEDDING_DIM = 384
MODEL_NAME = "BAAI/bge-small-en-v1.5"


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one `EMBEDDING_DIM`-sized vector per text."""


class FastEmbedEmbedder:
    """fastembed (ONNX, CPU) wrapper. The model downloads once on first use."""

    def __init__(self, model_name: str = MODEL_NAME):
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:
            raise RuntimeError("fastembed is not installed. Run: uv sync") from exc
        try:
            self._model = TextEmbedding(model_name=model_name)
        except Exception as exc:
            raise RuntimeError(f"Could not load embedding model {model_name}: {exc}") from exc

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[float(x) for x in vec] for vec in self._model.embed(texts)]


@lru_cache(maxsize=1)
def default_embedder() -> Embedder:
    return FastEmbedEmbedder()


def vector_literal(vec: list[float]) -> str:
    """Format a vector as a pgvector text literal, for use with `%s::vector`."""
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
