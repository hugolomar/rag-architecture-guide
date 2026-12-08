"""Unit tests for defensive initialization of FastEmbed vectorization adapter.

Verifies that model initialization failures in offline or sandboxed environments
raise actionable RuntimeError exceptions with explicit cache guidance.
"""

from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.cache_corpus_points import compute_corpus_cache_hash
from src.adapters.embeddings.fastembed_adapter import (
    FastEmbedAdapter,
    _resolve_fastembed_cache_dir,
)
from src.ingestion.config import IngestionConfig

pytestmark = pytest.mark.unit


# ==============================================================================
# Defensive Model Initialization & Operational Error Contract Tests
# ==============================================================================


@patch("src.adapters.embeddings.fastembed_adapter.TextEmbedding")
def test_dense_model_initialization_failure_raises_actionable_runtime_error(
    mock_text_embedding: object,
) -> None:
    """Verify that dense model loading errors raise a RuntimeError with cache instructions."""
    mock_text_embedding.side_effect = ConnectionError("Could not reach HuggingFace Hub")  # type: ignore[attr-defined]

    adapter = FastEmbedAdapter(
        dense_model_name="BAAI/bge-large-en-v1.5",
        sparse_model_name="Qdrant/bm25",
        dimension=1024,
    )

    with pytest.raises(
        RuntimeError,
        match=r"Failed to initialize dense model 'BAAI/bge-large-en-v1\.5'\..*ensure model weights are pre-cached",
    ):
        _ = adapter.dense_model


@patch("src.adapters.embeddings.fastembed_adapter.SparseTextEmbedding")
def test_sparse_model_initialization_failure_raises_actionable_runtime_error(
    mock_sparse_embedding: object,
) -> None:
    """Verify that sparse model loading errors raise a RuntimeError with cache instructions."""
    mock_sparse_embedding.side_effect = FileNotFoundError("Missing tokenizer.json")  # type: ignore[attr-defined]

    adapter = FastEmbedAdapter(
        dense_model_name="BAAI/bge-small-en-v1.5",
        sparse_model_name="Qdrant/bm25",
    )

    with pytest.raises(
        RuntimeError,
        match=r"Failed to initialize sparse model 'Qdrant/bm25'\..*ensure model weights are pre-cached",
    ):
        _ = adapter.sparse_model


@pytest.mark.parametrize(
    ("model_name", "expected_dimension"),
    [
        ("BAAI/bge-small-en-v1.5", 384),
        ("BAAI/bge-small-en", 384),
        ("BAAI/bge-base-en-v1.5", 768),
        ("BAAI/bge-large-en-v1.5", 1024),
    ],
)
def test_fastembed_adapter_resolves_dimensions_from_registry(
    model_name: str,
    expected_dimension: int,
) -> None:
    """Verify that FastEmbedAdapter auto-resolves dimension from model registry."""
    adapter = FastEmbedAdapter(
        dense_model_name=model_name,
        sparse_model_name="Qdrant/bm25",
    )
    assert adapter.dimension == expected_dimension


def test_fastembed_adapter_uses_explicit_dimension_override() -> None:
    """Verify that explicit dimension parameter takes precedence over auto-resolution."""
    adapter = FastEmbedAdapter(
        dense_model_name="BAAI/bge-small-en-v1.5",
        sparse_model_name="Qdrant/bm25",
        dimension=512,
    )
    assert adapter.dimension == 512


def test_fastembed_adapter_dimension_property() -> None:
    """Verify that FastEmbedAdapter exposes its configured vector dimension without loading models."""
    adapter = FastEmbedAdapter(
        dense_model_name="BAAI/bge-large-en-v1.5",
        sparse_model_name="Qdrant/bm25",
        dimension=1024,
    )
    assert adapter.dimension == 1024


def test_fastembed_cache_dir_prefers_injected_path_and_defaults_to_home_cache() -> None:
    """Verify persistent FastEmbed cache resolution uses injected path or home cache."""
    assert _resolve_fastembed_cache_dir(None) == str(Path.home() / ".cache" / "fastembed")
    assert _resolve_fastembed_cache_dir("  ") == str(Path.home() / ".cache" / "fastembed")
    assert _resolve_fastembed_cache_dir("/custom/models/cache") == "/custom/models/cache"


def test_corpus_cache_hash_invalidates_on_corpus_or_model_change(tmp_path: Path) -> None:
    """Verify corpus cache hash changes when manifest, raw markdown, or model config changes."""
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    doc_path = raw_dir / "policy.md"
    doc_path.write_text("# Policy v1\nInitial content.", encoding="utf-8")

    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text("[]", encoding="utf-8")

    cfg_small = IngestionConfig(
        RAG_DATA_DIR=raw_dir,
        RAG_MANIFEST_PATH=manifest_path,
        DENSE_MODEL_NAME="BAAI/bge-small-en-v1.5",
    )
    cfg_large = IngestionConfig(
        RAG_DATA_DIR=raw_dir,
        RAG_MANIFEST_PATH=manifest_path,
        DENSE_MODEL_NAME="BAAI/bge-large-en-v1.5",
    )

    hash_v1 = compute_corpus_cache_hash(cfg_small)
    assert hash_v1 != compute_corpus_cache_hash(cfg_large)

    doc_path.write_text("# Policy v2\nUpdated content.", encoding="utf-8")
    assert compute_corpus_cache_hash(cfg_small) != hash_v1


@patch("src.adapters.embeddings.fastembed_adapter.SparseTextEmbedding")
@patch("src.adapters.embeddings.fastembed_adapter.TextEmbedding")
def test_fastembed_adapter_warmup_eagerly_loads_both_models(
    mock_text_embedding: object,
    mock_sparse_embedding: object,
) -> None:
    """Verify warmup() eagerly initializes both dense and sparse ONNX models."""
    adapter = FastEmbedAdapter(
        dense_model_name="BAAI/bge-small-en-v1.5",
        sparse_model_name="Qdrant/bm25",
        dimension=384,
    )

    adapter.warmup()

    mock_text_embedding.assert_called_once()  # type: ignore[attr-defined]
    mock_sparse_embedding.assert_called_once()  # type: ignore[attr-defined]


@patch("src.adapters.embeddings.fastembed_adapter.SparseTextEmbedding")
@patch("src.adapters.embeddings.fastembed_adapter.TextEmbedding")
def test_fastembed_adapter_forwards_explicit_threads_cap(
    mock_text_embedding: object,
    mock_sparse_embedding: object,
) -> None:
    """Verify configured ONNX thread cap is forwarded to both FastEmbed models."""
    adapter = FastEmbedAdapter(
        dense_model_name="BAAI/bge-small-en-v1.5",
        sparse_model_name="Qdrant/bm25",
        dimension=384,
        threads=2,
    )

    adapter.warmup()

    _, dense_kwargs = mock_text_embedding.call_args  # type: ignore[attr-defined]
    _, sparse_kwargs = mock_sparse_embedding.call_args  # type: ignore[attr-defined]
    assert dense_kwargs["threads"] == 2
    assert sparse_kwargs["threads"] == 2


def test_fastembed_adapter_fails_loudly_on_unknown_dense_model() -> None:
    """Verify unsupported dense model names fail loudly instead of guessing dimension."""
    with pytest.raises(ValueError, match="Unsupported dense embedding model"):
        FastEmbedAdapter(
            dense_model_name="unknown/nonexistent-embedding-model",
            sparse_model_name="Qdrant/bm25",
        )


@patch("src.adapters.embeddings.fastembed_adapter.TextEmbedding")
def test_fastembed_adapter_fails_loudly_when_model_registry_errors(
    mock_text_embedding: object,
) -> None:
    """Verify registry lookup failures propagate loudly instead of falling back to 1024."""
    mock_text_embedding.list_supported_models.side_effect = RuntimeError("registry unavailable")  # type: ignore[attr-defined]

    with pytest.raises(RuntimeError, match="Failed to resolve dimension"):
        FastEmbedAdapter(
            dense_model_name="BAAI/bge-small-en-v1.5",
            sparse_model_name="Qdrant/bm25",
        )


@patch("src.adapters.embeddings.fastembed_adapter.SparseTextEmbedding")
@patch("src.adapters.embeddings.fastembed_adapter.TextEmbedding")
def test_fastembed_adapter_lazy_init_is_thread_safe(
    mock_text_embedding: object,
    mock_sparse_embedding: object,
) -> None:
    """Verify concurrent threads initialize dense and sparse ONNX models only once."""
    import time
    from concurrent.futures import ThreadPoolExecutor

    def _slow_ctor(*args: object, **kwargs: object) -> object:
        time.sleep(0.02)
        return object()

    mock_text_embedding.side_effect = _slow_ctor  # type: ignore[attr-defined]
    mock_sparse_embedding.side_effect = _slow_ctor  # type: ignore[attr-defined]

    adapter = FastEmbedAdapter(
        dense_model_name="BAAI/bge-small-en-v1.5",
        sparse_model_name="Qdrant/bm25",
        dimension=384,
    )

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(adapter.warmup) for _ in range(6)]
        for f in futures:
            f.result()

    mock_text_embedding.assert_called_once()  # type: ignore[attr-defined]
    mock_sparse_embedding.assert_called_once()  # type: ignore[attr-defined]
