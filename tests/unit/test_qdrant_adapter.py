"""Unit tests for QdrantStorageAdapter collection initialization and index setup."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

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


def test_qdrant_storage_adapter_passes_batch_timeout() -> None:
    """Verify QdrantStorageAdapter configures a non-default batch timeout on QdrantClient."""
    with patch("src.adapters.storage.qdrant_adapter.QdrantClient") as mock_qdrant_cls:
        QdrantStorageAdapter(vector_size=384, host="qdrant", port=6333)
        mock_qdrant_cls.assert_called_once_with(host="qdrant", port=6333, timeout=120)
