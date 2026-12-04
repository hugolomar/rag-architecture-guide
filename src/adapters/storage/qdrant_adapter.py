"""Qdrant storage writer adapter implementing ChunkStorageWriterPort.

Initializes hybrid collections with named dense and sparse vectors, creates
governance payload indexes, and persists vectorized chunks with full metadata.
"""

import uuid
from collections.abc import Sequence

from qdrant_client import QdrantClient
from qdrant_client.http import models
from qdrant_client.http.exceptions import UnexpectedResponse

from src.domain.exceptions import CollectionParityError, StorageProviderError
from src.domain.models import VectorizedChunk
from src.domain.ports.storage import ChunkStorageWriterPort

# Deterministic namespace for chunk point UUID generation
CHUNK_UUID_NAMESPACE = uuid.UUID("a2c7e0f1-4b82-4f31-897b-9c8e1a4d5e2f")


class QdrantStorageAdapter(ChunkStorageWriterPort):
    """Outbound adapter for persisting governed chunks to Qdrant."""

    def __init__(
        self,
        client: QdrantClient,
        vector_size: int,
        dense_model_name: str,
        sparse_model_name: str,
    ) -> None:
        """Initialize with an active QdrantClient, target dimensionality, and model identities.

        Args:
            client: Connected QdrantClient instance.
            vector_size: Dimensionality of dense vectors to be stored in collections.
            dense_model_name: Canonical identifier of the dense embedding model.
            sparse_model_name: Canonical identifier of the sparse embedding model.
        """
        self.client = client
        self.vector_size = vector_size
        self.dense_model_name = dense_model_name
        self.sparse_model_name = sparse_model_name

    def ensure_collection(self, collection_name: str) -> None:
        """Create collection with model metadata and payload indexes, or verify parity.

        Args:
            collection_name: Target Qdrant collection name.

        Raises:
            CollectionParityError: If an existing collection has mismatched dimensionality
                or embedding model identity.
            StorageProviderError: If Qdrant communication or collection setup fails.
        """
        try:
            collections = self.client.get_collections().collections
            existing_names = {col.name for col in collections}

            if collection_name not in existing_names:
                # Configure named dense and sparse vectors with embedding model identity metadata
                self.client.create_collection(
                    collection_name=collection_name,
                    vectors_config={
                        "dense": models.VectorParams(
                            size=self.vector_size,
                            distance=models.Distance.COSINE,
                        )
                    },
                    sparse_vectors_config={
                        "sparse": models.SparseVectorParams(
                            index=models.SparseIndexParams(on_disk=False),
                            modifier=models.Modifier.IDF,
                        )
                    },
                    metadata={
                        "dense_model_name": self.dense_model_name,
                        "sparse_model_name": self.sparse_model_name,
                        "dense_dimension": self.vector_size,
                    },
                )
            else:
                self._verify_collection_parity(collection_name)

            self._ensure_payload_indexes(collection_name)
        except CollectionParityError:
            raise
        except Exception as exc:
            raise StorageProviderError(
                f"Failed to initialize Qdrant collection '{collection_name}': {exc}"
            ) from exc

    def _verify_collection_parity(self, collection_name: str) -> None:
        """Verify existing collection vector dimensions and embedding model identity."""
        info = self.client.get_collection(collection_name)
        vectors = info.config.params.vectors
        if isinstance(vectors, dict) and "dense" in vectors:
            existing_dim = vectors["dense"].size
            if existing_dim != self.vector_size:
                raise CollectionParityError(
                    f"Collection '{collection_name}' dense dimension mismatch: "
                    f"expected {self.vector_size}, found {existing_dim}. "
                    "Changing embedding models requires creating a new collection and re-indexing."
                )

        metadata = info.config.metadata or {}
        existing_dense = metadata.get("dense_model_name")
        existing_sparse = metadata.get("sparse_model_name")
        if existing_dense != self.dense_model_name or existing_sparse != self.sparse_model_name:
            raise CollectionParityError(
                f"Collection '{collection_name}' embedding model identity mismatch: "
                f"expected ({self.dense_model_name}, {self.sparse_model_name}), "
                f"found ({existing_dense}, {existing_sparse}). "
                "Changing embedding models requires creating a new collection and re-indexing."
            )

    def _ensure_payload_indexes(self, collection_name: str) -> None:
        """Create keyword payload indexes required for pre-inference filtering.

        Args:
            collection_name: Target Qdrant collection name.
        """
        indexed_fields = ["doc_id", "allowed_groups", "status", "department", "classification"]
        for field in indexed_fields:
            try:
                self.client.create_payload_index(
                    collection_name=collection_name,
                    field_name=field,
                    field_schema=models.PayloadSchemaType.KEYWORD,
                )
            except UnexpectedResponse as exc:
                # If index already exists, status is typically 409 or message indicates duplicate
                if "already exists" in str(exc).lower() or exc.status_code == 409:
                    continue
                raise

    def upsert_chunks(self, collection_name: str, chunks: Sequence[VectorizedChunk]) -> int:
        """Persist a batch of vectorized chunks into Qdrant.

        Args:
            collection_name: Target collection name.
            chunks: Sequence of VectorizedChunk instances.

        Returns:
            Number of points successfully upserted.
        """
        if not chunks:
            return 0

        points: list[models.PointStruct] = []
        for vchunk in chunks:
            chunk = vchunk.chunk

            # Generate deterministic UUID from chunk_id for idempotency
            point_id = str(uuid.uuid5(CHUNK_UUID_NAMESPACE, chunk.chunk_id))

            payload = {
                "chunk_id": chunk.chunk_id,
                "doc_id": chunk.doc_id,
                "allowed_groups": [g.value for g in chunk.allowed_groups],
                "status": chunk.status.value,
                "department": chunk.department.value,
                "classification": chunk.classification.value,
                "chunk_index": chunk.chunk_index,
                "text": chunk.text,
                "is_tabular": chunk.is_tabular,
            }

            vectors = {
                "dense": vchunk.dense_vector,
                "sparse": models.SparseVector(
                    indices=vchunk.sparse_indices,
                    values=vchunk.sparse_values,
                ),
            }

            points.append(
                models.PointStruct(
                    id=point_id,
                    vector=vectors,
                    payload=payload,
                )
            )

        # Batch upsert in batches of 50
        batch_size = 50
        total_upserted = 0
        try:
            for i in range(0, len(points), batch_size):
                batch = points[i : i + batch_size]
                self.client.upsert(
                    collection_name=collection_name,
                    points=batch,
                    wait=True,
                )
                total_upserted += len(batch)
        except Exception as exc:
            raise StorageProviderError(
                f"Failed to upsert chunks into Qdrant collection '{collection_name}': {exc}"
            ) from exc

        return total_upserted
