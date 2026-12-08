"""Unit tests for QdrantStorageAdapter collection initialization and index setup."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from httpx import Headers
from qdrant_client.http import models
from qdrant_client.http.exceptions import UnexpectedResponse

from src.adapters.storage.qdrant_adapter import QdrantStorageAdapter

pytestmark = pytest.mark.unit


# ==========================================
# COLLECTION INITIALIZATION & PAYLOAD INDEXES
# ==========================================


def test_ensure_collection_creates_payload_indexes_on_initial_creation() -> None:
    """Verify payload keyword indexes are created immediately when a new collection is created."""
    mock_client = MagicMock()
    mock_client.get_collections.return_value = SimpleNamespace(collections=[])

    adapter = QdrantStorageAdapter(
        client=mock_client,
        vector_size=384,
        dense_model_name="BAAI/bge-small-en-v1.5",
        sparse_model_name="Qdrant/bm25",
    )

    adapter.ensure_collection("governed_documents")

    mock_client.create_collection.assert_called_once()
    indexed_fields = {
        call.kwargs["field_name"] for call in mock_client.create_payload_index.call_args_list
    }
    assert indexed_fields == {
        "doc_id",
        "allowed_groups",
        "status",
        "department",
        "classification",
    }
    for call in mock_client.create_payload_index.call_args_list:
        assert call.kwargs["collection_name"] == "governed_documents"
        assert call.kwargs["field_schema"] == models.PayloadSchemaType.KEYWORD


def test_ensure_collection_verifies_parity_and_ignores_duplicate_indexes() -> None:
    """Verify existing collection parity check tolerates pre-existing payload indexes."""
    mock_client = MagicMock()
    mock_client.get_collections.return_value = SimpleNamespace(
        collections=[SimpleNamespace(name="governed_documents")]
    )
    mock_client.get_collection.return_value = SimpleNamespace(
        config=SimpleNamespace(
            params=SimpleNamespace(vectors={"dense": SimpleNamespace(size=384)}),
            metadata={
                "dense_model_name": "BAAI/bge-small-en-v1.5",
                "sparse_model_name": "Qdrant/bm25",
            },
        )
    )
    mock_client.create_payload_index.side_effect = UnexpectedResponse(
        status_code=409,
        reason_phrase="Conflict",
        content=b"already exists",
        headers=Headers(),
    )

    adapter = QdrantStorageAdapter(
        client=mock_client,
        vector_size=384,
        dense_model_name="BAAI/bge-small-en-v1.5",
        sparse_model_name="Qdrant/bm25",
    )

    adapter.ensure_collection("governed_documents")

    mock_client.create_collection.assert_not_called()
    assert mock_client.create_payload_index.call_count == 5


def test_ensure_collection_raises_on_model_identity_mismatch() -> None:
    """Verify existing collection fails loudly when embedding model metadata mismatches."""
    mock_client = MagicMock()
    mock_client.get_collections.return_value = SimpleNamespace(
        collections=[SimpleNamespace(name="governed_documents")]
    )
    mock_client.get_collection.return_value = SimpleNamespace(
        config=SimpleNamespace(
            params=SimpleNamespace(vectors={"dense": SimpleNamespace(size=384)}),
            metadata={
                "dense_model_name": "intfloat/e5-small-v2",
                "sparse_model_name": "Qdrant/bm25",
            },
        )
    )

    adapter = QdrantStorageAdapter(
        client=mock_client,
        vector_size=384,
        dense_model_name="BAAI/bge-small-en-v1.5",
        sparse_model_name="Qdrant/bm25",
    )

    with pytest.raises(ValueError, match="model identity mismatch"):
        adapter.ensure_collection("governed_documents")


# ==========================================
# RETRIEVAL GOVERNANCE PAYLOAD VALIDATION
# ==========================================


@pytest.mark.parametrize(
    "corrupt_payload",
    [
        {
            "chunk_id": "DOC-ENG-001#c0",
            "doc_id": "DOC-ENG-001",
            "text": "Missing status field.",
            "allowed_groups": ["engineering-core"],
            "department": "Engineering",
            "classification": "internal",
        },
        {
            "chunk_id": "DOC-ENG-001#c0",
            "doc_id": "DOC-ENG-001",
            "text": "Missing department field.",
            "allowed_groups": ["engineering-core"],
            "status": "current",
            "classification": "internal",
        },
        {
            "chunk_id": "DOC-ENG-001#c0",
            "doc_id": "DOC-ENG-001",
            "text": "Missing classification field.",
            "allowed_groups": ["engineering-core"],
            "status": "current",
            "department": "Engineering",
        },
        {
            "chunk_id": "DOC-ENG-001#c0",
            "doc_id": "DOC-ENG-001",
            "text": "Empty allowed_groups.",
            "allowed_groups": [],
            "status": "current",
            "department": "Engineering",
            "classification": "internal",
        },
        {
            "chunk_id": "DOC-ENG-001#c0",
            "doc_id": "DOC-ENG-001",
            "text": "Invalid status value.",
            "allowed_groups": ["engineering-core"],
            "status": "unknown-lifecycle",
            "department": "Engineering",
            "classification": "internal",
        },
    ],
)
def test_retrieval_adapter_rejects_missing_or_invalid_governance_metadata(
    corrupt_payload: dict[str, object],
) -> None:
    """Verify QdrantRetrievalAdapter fails loudly instead of inventing default governance fields."""
    from src.adapters.retrieval.qdrant_retrieval import QdrantRetrievalAdapter
    from src.domain.enums import IdPGroup
    from src.domain.exceptions import RetrievalProviderError

    mock_embedder = MagicMock()
    mock_embedder.dimension = 384
    mock_embedder.dense_model_name = "BAAI/bge-small-en-v1.5"
    mock_embedder.sparse_model_name = "Qdrant/bm25"
    mock_embedder.embed_dense.return_value = [[0.1] * 384]
    mock_embedder.embed_sparse.return_value = [([1], [1.0])]

    mock_client = MagicMock()
    mock_client.get_collection.return_value = SimpleNamespace(
        config=SimpleNamespace(
            params=SimpleNamespace(vectors={"dense": SimpleNamespace(size=384)}),
            metadata={
                "dense_model_name": "BAAI/bge-small-en-v1.5",
                "sparse_model_name": "Qdrant/bm25",
            },
        )
    )
    mock_client.query_points.return_value = SimpleNamespace(
        points=[SimpleNamespace(id="pt-1", score=0.9, payload=corrupt_payload)]
    )

    adapter = QdrantRetrievalAdapter(
        client=mock_client,
        embedder=mock_embedder,
        collection_name="governed_documents",
    )

    with pytest.raises(RetrievalProviderError, match="governance metadata"):
        adapter.retrieve("Docker networking", {IdPGroup.ENGINEERING_CORE}, top_k=3)


@pytest.mark.parametrize(
    "bad_text_payload",
    [
        {
            "chunk_id": "DOC-ENG-001#c0",
            "doc_id": "DOC-ENG-001",
            "allowed_groups": ["engineering-core"],
            "status": "current",
            "department": "Engineering",
            "classification": "internal",
        },
        {
            "chunk_id": "DOC-ENG-001#c0",
            "doc_id": "DOC-ENG-001",
            "text": None,
            "allowed_groups": ["engineering-core"],
            "status": "current",
            "department": "Engineering",
            "classification": "internal",
        },
    ],
)
def test_retrieval_adapter_rejects_missing_or_non_string_text(
    bad_text_payload: dict[str, object],
) -> None:
    """Verify QdrantRetrievalAdapter rejects missing or non-string chunk text."""
    from src.adapters.retrieval.qdrant_retrieval import QdrantRetrievalAdapter
    from src.domain.enums import IdPGroup
    from src.domain.exceptions import RetrievalProviderError

    mock_embedder = MagicMock()
    mock_embedder.dimension = 384
    mock_embedder.dense_model_name = "BAAI/bge-small-en-v1.5"
    mock_embedder.sparse_model_name = "Qdrant/bm25"
    mock_embedder.embed_dense.return_value = [[0.1] * 384]
    mock_embedder.embed_sparse.return_value = [([1], [1.0])]

    mock_client = MagicMock()
    mock_client.get_collection.return_value = SimpleNamespace(
        config=SimpleNamespace(
            params=SimpleNamespace(vectors={"dense": SimpleNamespace(size=384)}),
            metadata={
                "dense_model_name": "BAAI/bge-small-en-v1.5",
                "sparse_model_name": "Qdrant/bm25",
            },
        )
    )
    mock_client.query_points.return_value = SimpleNamespace(
        points=[SimpleNamespace(id="pt-1", score=0.9, payload=bad_text_payload)]
    )

    adapter = QdrantRetrievalAdapter(
        client=mock_client,
        embedder=mock_embedder,
        collection_name="governed_documents",
    )

    with pytest.raises(RetrievalProviderError, match="text"):
        adapter.retrieve("Docker networking", {IdPGroup.ENGINEERING_CORE}, top_k=3)


def test_retrieval_adapter_parity_check_is_thread_safe() -> None:
    """Verify concurrent retrieve() calls execute collection parity verification only once."""
    import time
    from concurrent.futures import ThreadPoolExecutor

    from src.adapters.retrieval.qdrant_retrieval import QdrantRetrievalAdapter
    from src.domain.enums import IdPGroup

    mock_embedder = MagicMock()
    mock_embedder.dimension = 384
    mock_embedder.dense_model_name = "BAAI/bge-small-en-v1.5"
    mock_embedder.sparse_model_name = "Qdrant/bm25"
    mock_embedder.embed_dense.return_value = [[0.1] * 384]
    mock_embedder.embed_sparse.return_value = [([1], [1.0])]

    mock_client = MagicMock()

    def _slow_get_collection(name: str) -> SimpleNamespace:
        time.sleep(0.02)
        return SimpleNamespace(
            config=SimpleNamespace(
                params=SimpleNamespace(vectors={"dense": SimpleNamespace(size=384)}),
                metadata={
                    "dense_model_name": "BAAI/bge-small-en-v1.5",
                    "sparse_model_name": "Qdrant/bm25",
                },
            )
        )

    mock_client.get_collection.side_effect = _slow_get_collection
    mock_client.query_points.return_value = SimpleNamespace(points=[])

    adapter = QdrantRetrievalAdapter(
        client=mock_client,
        embedder=mock_embedder,
        collection_name="governed_documents",
    )

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [
            pool.submit(adapter.retrieve, "Docker networking", {IdPGroup.ENGINEERING_CORE}, 3)
            for _ in range(6)
        ]
        for f in futures:
            f.result()

    mock_client.get_collection.assert_called_once_with("governed_documents")


def test_retrieval_adapter_empty_groups_skips_qdrant_calls() -> None:
    """Verify empty caller_groups returns [] without querying Qdrant or checking parity."""
    from src.adapters.retrieval.qdrant_retrieval import QdrantRetrievalAdapter

    mock_embedder = MagicMock()
    mock_client = MagicMock()
    adapter = QdrantRetrievalAdapter(
        client=mock_client,
        embedder=mock_embedder,
        collection_name="governed_documents",
    )

    result = adapter.retrieve("Docker networking", set(), top_k=3)

    assert result == []
    mock_client.get_collection.assert_not_called()
    mock_client.query_points.assert_not_called()


def test_retrieval_adapter_overfetches_to_prioritize_current_over_deprecated() -> None:
    """Verify retrieval overfetches before truncating so CURRENT outranks DEPRECATED in top_k."""
    from src.adapters.retrieval.qdrant_retrieval import QdrantRetrievalAdapter
    from src.domain.enums import IdPGroup, LifecycleStatus

    mock_embedder = MagicMock()
    mock_embedder.dimension = 384
    mock_embedder.dense_model_name = "BAAI/bge-small-en-v1.5"
    mock_embedder.sparse_model_name = "Qdrant/bm25"
    mock_embedder.embed_dense.return_value = [[0.1] * 384]
    mock_embedder.embed_sparse.return_value = [([1], [1.0])]

    mock_client = MagicMock()
    mock_client.get_collection.return_value = SimpleNamespace(
        config=SimpleNamespace(
            params=SimpleNamespace(vectors={"dense": SimpleNamespace(size=384)}),
            metadata={
                "dense_model_name": "BAAI/bge-small-en-v1.5",
                "sparse_model_name": "Qdrant/bm25",
            },
        )
    )
    mock_client.query_points.return_value = SimpleNamespace(
        points=[
            SimpleNamespace(
                id="pt-dep-1",
                score=0.95,
                payload={
                    "chunk_id": "DOC-ENG-002#c0",
                    "doc_id": "DOC-ENG-002",
                    "text": "Deprecated guide 1.",
                    "allowed_groups": ["engineering-core"],
                    "status": "deprecated",
                    "department": "Engineering",
                    "classification": "internal",
                },
            ),
            SimpleNamespace(
                id="pt-dep-2",
                score=0.90,
                payload={
                    "chunk_id": "DOC-ENG-003#c0",
                    "doc_id": "DOC-ENG-003",
                    "text": "Deprecated guide 2.",
                    "allowed_groups": ["engineering-core"],
                    "status": "deprecated",
                    "department": "Engineering",
                    "classification": "internal",
                },
            ),
            SimpleNamespace(
                id="pt-cur-1",
                score=0.80,
                payload={
                    "chunk_id": "DOC-ENG-001#c0",
                    "doc_id": "DOC-ENG-001",
                    "text": "Current guide.",
                    "allowed_groups": ["engineering-core"],
                    "status": "current",
                    "department": "Engineering",
                    "classification": "internal",
                },
            ),
        ]
    )

    adapter = QdrantRetrievalAdapter(
        client=mock_client,
        embedder=mock_embedder,
        collection_name="governed_documents",
    )

    results = adapter.retrieve("Docker networking", {IdPGroup.ENGINEERING_CORE}, top_k=2)

    assert mock_client.query_points.call_args.kwargs["limit"] == 4
    assert [r.doc_id for r in results] == ["DOC-ENG-001", "DOC-ENG-002"]
    assert results[0].status == LifecycleStatus.CURRENT


def test_storage_adapter_wraps_transport_errors_in_storage_provider_error() -> None:
    """Verify QdrantStorageAdapter wraps client connectivity failures in StorageProviderError."""
    from src.domain.exceptions import StorageProviderError

    mock_client = MagicMock()
    mock_client.get_collections.side_effect = OSError("connection refused")

    adapter = QdrantStorageAdapter(
        client=mock_client,
        vector_size=384,
        dense_model_name="BAAI/bge-small-en-v1.5",
        sparse_model_name="Qdrant/bm25",
    )

    with pytest.raises(StorageProviderError, match="Failed to initialize Qdrant collection"):
        adapter.ensure_collection("governed_documents")
