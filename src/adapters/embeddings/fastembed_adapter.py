"""FastEmbed vectorization adapter implementing EmbedderPort.

Generates dual representations for hybrid search using configurable dense ONNX
embeddings and sparse lexical BM25 token weights.
"""

import threading
from collections.abc import Sequence
from pathlib import Path

from fastembed import SparseTextEmbedding, TextEmbedding

from src.domain.models import GovernedChunk, VectorizedChunk
from src.domain.ports.embeddings import EmbedderPort


def _resolve_fastembed_cache_dir(cache_dir: str | None = None) -> str:
    """Resolve persistent FastEmbed cache directory from explicit path or user home."""
    if cache_dir is not None and cache_dir.strip():
        return cache_dir.strip()
    return str(Path.home() / ".cache" / "fastembed")


class FastEmbedAdapter(EmbedderPort):
    """Adapter for generating dense and sparse embeddings via FastEmbed."""

    def __init__(
        self,
        dense_model_name: str,
        sparse_model_name: str,
        dimension: int | None = None,
        batch_size: int = 32,
        cache_dir: str | None = None,
        threads: int | None = None,
    ) -> None:
        """Initialize the FastEmbed models with lazy loading.

        Args:
            dense_model_name: HuggingFace identifier for dense ONNX embedding model.
            sparse_model_name: Identifier for sparse BM25 model.
            dimension: Optional vector dimension. If None, auto-resolved from FastEmbed registry.
            batch_size: Number of text chunks per inference batch. Default is 32 to bound
                peak process memory below 1.2 GB and prevent CPU cache thrashing on large
                transformer models (FastEmbed's default of 256 spikes RAM beyond 13 GB on CPU).
            cache_dir: Optional persistent directory for pre-cached FastEmbed ONNX weights.
            threads: Optional ONNX Runtime CPU thread count for inference.
        """
        self._dense_model_name = dense_model_name
        self._sparse_model_name = sparse_model_name
        self._dimension = (
            dimension if dimension is not None else self._resolve_dimension(dense_model_name)
        )
        self.batch_size = batch_size
        self._cache_dir = _resolve_fastembed_cache_dir(cache_dir)
        self._threads = threads
        self._model_lock = threading.Lock()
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
    def _resolve_dimension(model_name: str) -> int:
        """Resolve vector dimensionality for a supported FastEmbed dense model."""
        try:
            supported = TextEmbedding.list_supported_models()
        except Exception as exc:
            raise RuntimeError(
                f"Failed to resolve dimension for dense model '{model_name}': {exc}"
            ) from exc

        for model_desc in supported:
            if model_desc.get("model", "").lower() == model_name.lower():
                dim = model_desc.get("dim")
                if isinstance(dim, int) and dim > 0:
                    return dim

        raise ValueError(
            f"Unsupported dense embedding model '{model_name}': specify dimension explicitly."
        )

    @property
    def dimension(self) -> int:
        """Dimensionality of dense vectors produced by the active dense model."""
        return self._dimension

    @property
    def dense_model(self) -> TextEmbedding:
        """Lazily initialize the dense ONNX model."""
        if self._dense_model is None:
            with self._model_lock:
                if self._dense_model is None:
                    try:
                        self._dense_model = TextEmbedding(
                            model_name=self.dense_model_name,
                            cache_dir=self._cache_dir,
                            threads=self._threads,
                        )
                    except Exception as exc:
                        raise RuntimeError(
                            f"Failed to initialize dense model '{self.dense_model_name}'. "
                            "In offline, sandboxed, or air-gapped environments, ensure model weights "
                            f"are pre-cached in '{self._cache_dir}' before execution."
                        ) from exc
        return self._dense_model

    @property
    def sparse_model(self) -> SparseTextEmbedding:
        """Lazily initialize the sparse BM25 model."""
        if self._sparse_model is None:
            with self._model_lock:
                if self._sparse_model is None:
                    try:
                        self._sparse_model = SparseTextEmbedding(
                            model_name=self.sparse_model_name,
                            cache_dir=self._cache_dir,
                            threads=self._threads,
                        )
                    except Exception as exc:
                        raise RuntimeError(
                            f"Failed to initialize sparse model '{self.sparse_model_name}'. "
                            "In offline, sandboxed, or air-gapped environments, ensure model weights "
                            f"are pre-cached in '{self._cache_dir}' before execution."
                        ) from exc
        return self._sparse_model

    def warmup(self) -> None:
        """Eagerly load both dense and sparse ONNX models into memory."""
        _ = self.dense_model
        _ = self.sparse_model

    def embed_dense(self, texts: list[str]) -> list[list[float]]:
        """Generate dense semantic vectors matching the configured model dimension.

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
