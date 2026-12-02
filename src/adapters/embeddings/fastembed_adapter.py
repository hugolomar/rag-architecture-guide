"""FastEmbed vectorization adapter implementing EmbedderPort.

Generates dual representations for hybrid search:
- Dense: BAAI/bge-large-en-v1.5 (1024 dimensions, ONNX runtime)
- Sparse: Qdrant/bm25 (lexical token weights)
"""

import os
from collections.abc import Sequence
from pathlib import Path

from fastembed import SparseTextEmbedding, TextEmbedding

from src.domain.models import GovernedChunk, VectorizedChunk
from src.domain.ports.embeddings import EmbedderPort


def _resolve_fastembed_cache_dir() -> str:
    """Resolve persistent FastEmbed cache directory from environment or user home."""
    configured = os.getenv("FASTEMBED_CACHE_PATH", "").strip()
    if configured:
        return configured
    return str(Path.home() / ".cache" / "fastembed")


class FastEmbedAdapter(EmbedderPort):
    """Adapter for generating dense and sparse embeddings via FastEmbed."""

    def __init__(
        self,
        dense_model_name: str = "BAAI/bge-large-en-v1.5",
        sparse_model_name: str = "Qdrant/bm25",
        dimension: int | None = None,
        batch_size: int = 32,
    ) -> None:
        """Initialize the FastEmbed models with lazy loading.

        Args:
            dense_model_name: HuggingFace identifier for dense ONNX embedding model.
            sparse_model_name: Identifier for sparse BM25 model.
            dimension: Optional vector dimension. If None, auto-resolved from FastEmbed registry.
            batch_size: Number of text chunks per inference batch. Default is 32 to bound
                peak process memory below 1.2 GB and prevent CPU cache thrashing on 1024-dim
                transformer models (FastEmbed's default of 256 spikes RAM beyond 13 GB on CPU).
        """
        self._dense_model_name = dense_model_name
        self._sparse_model_name = sparse_model_name
        self._dimension = (
            dimension if dimension is not None else self._resolve_dimension(dense_model_name)
        )
        self.batch_size = batch_size
        self._cache_dir = _resolve_fastembed_cache_dir()
        self._dense_model: TextEmbedding | None = None
        self._sparse_model: SparseTextEmbedding | None = None

    @property
    def dense_model_name(self) -> str:
        """Identifier of the configured dense ONNX embedding model."""
        return self._dense_model_name

    @property
    def sparse_model_name(self) -> str:
        """Identifier of the configured sparse BM25 embedding model."""
        return self._sparse_model_name

    @staticmethod
    def _resolve_dimension(model_name: str, fallback: int = 1024) -> int:
        """Resolve vector dimensionality for a supported FastEmbed dense model."""
        try:
            for model_desc in TextEmbedding.list_supported_models():
                if model_desc.get("model", "").lower() == model_name.lower():
                    return int(model_desc.get("dim", fallback))
        except Exception:
            pass
        return fallback

    @property
    def dimension(self) -> int:
        """Dimensionality of dense vectors produced by the active dense model."""
        return self._dimension

    @property
    def dense_model(self) -> TextEmbedding:
        """Lazily initialize the dense ONNX model."""
        if self._dense_model is None:
            try:
                self._dense_model = TextEmbedding(
                    model_name=self.dense_model_name,
                    cache_dir=self._cache_dir,
                )
            except Exception as exc:
                raise RuntimeError(
                    f"Failed to initialize dense model '{self.dense_model_name}'. "
                    "In offline, sandboxed, or air-gapped environments, ensure model weights "
                    "are pre-cached in ~/.cache/fastembed/ before execution."
                ) from exc
        return self._dense_model

    @property
    def sparse_model(self) -> SparseTextEmbedding:
        """Lazily initialize the sparse BM25 model."""
        if self._sparse_model is None:
            try:
                self._sparse_model = SparseTextEmbedding(
                    model_name=self.sparse_model_name,
                    cache_dir=self._cache_dir,
                )
            except Exception as exc:
                raise RuntimeError(
                    f"Failed to initialize sparse model '{self.sparse_model_name}'. "
                    "In offline, sandboxed, or air-gapped environments, ensure model weights "
                    "are pre-cached in ~/.cache/fastembed/ before execution."
                ) from exc
        return self._sparse_model

    def warmup(self) -> None:
        """Eagerly load both dense and sparse ONNX models into memory."""
        _ = self.dense_model
        _ = self.sparse_model

    def embed_dense(self, texts: list[str]) -> list[list[float]]:
        """Generate 1024-dimensional dense semantic vectors.

        Args:
            texts: List of strings to embed.

        Returns:
            List of float vectors.
        """
        if not texts:
            return []
        embeddings = list(self.dense_model.embed(texts, batch_size=self.batch_size))
        return [emb.tolist() for emb in embeddings]

    def embed_sparse(self, texts: list[str]) -> list[tuple[list[int], list[float]]]:
        """Generate sparse BM25 token indices and weights.

        Args:
            texts: List of strings to vectorize.

        Returns:
            List of tuples (indices, values).
        """
        if not texts:
            return []
        sparse_embeddings = list(self.sparse_model.embed(texts, batch_size=self.batch_size))
        results: list[tuple[list[int], list[float]]] = []
        for emb in sparse_embeddings:
            results.append((emb.indices.tolist(), emb.values.tolist()))
        return results

    def vectorize_chunks(self, chunks: Sequence[GovernedChunk]) -> list[VectorizedChunk]:
        """Convert governed text chunks into enriched VectorizedChunk instances.

        Args:
            chunks: Sequence of GovernedChunk models to vectorize.

        Returns:
            List of VectorizedChunk instances with dense and sparse representations.
        """
        if not chunks:
            return []

        texts = [chunk.text for chunk in chunks]
        dense_vectors = self.embed_dense(texts)
        sparse_vectors = self.embed_sparse(texts)

        vectorized: list[VectorizedChunk] = []
        for chunk, dense, (sparse_idx, sparse_val) in zip(chunks, dense_vectors, sparse_vectors):
            vectorized.append(
                VectorizedChunk(
                    chunk=chunk,
                    dense_vector=dense,
                    sparse_indices=sparse_idx,
                    sparse_values=sparse_val,
                )
            )

        return vectorized
