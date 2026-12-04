"""Qdrant hybrid retrieval adapter implementing RetrievalPort.

Performs reciprocal rank fusion (RRF) between dense and sparse vector representations
while strictly enforcing deterministic pre-inference security trimming (allowed_groups
intersection) and lifecycle filtering (excluding archived documents).
"""

import threading
from typing import Any

from qdrant_client import QdrantClient, models

from src.domain.enums import Classification, Department, IdPGroup, LifecycleStatus
from src.domain.exceptions import RetrievalProviderError
from src.domain.governance import prioritize_current_evidence
from src.domain.ports.embeddings import EmbedderPort
from src.domain.ports.retrieval import RetrievalPort
from src.domain.queries import RetrievedChunk


class QdrantRetrievalAdapter(RetrievalPort):
    """Retrieval adapter executing security-trimmed hybrid search in Qdrant."""

    def __init__(
        self,
        client: QdrantClient,
        embedder: EmbedderPort,
        collection_name: str,
    ) -> None:
        """Initialize the retrieval adapter.

        Args:
            client: Connected QdrantClient instance.
            embedder: Embedding provider conforming to EmbedderPort.
            collection_name: Target collection storing governed chunks.
        """
        self.client = client
        self.embedder = embedder
        self.collection_name = collection_name
        self._parity_lock = threading.Lock()
        self._parity_verified = False

    def verify_collection_compatibility(self) -> None:
        """Verify collection existence, dimension, and embedding model identity.

        Raises:
            RetrievalProviderError: When the collection is missing, unreachable,
                or its recorded vector dimension / embedding model identity does not
                match the active query embedder.
        """
        try:
            info = self.client.get_collection(self.collection_name)
        except Exception as exc:
            raise RetrievalProviderError(
                f"Failed to verify collection '{self.collection_name}': {exc}"
            ) from exc

        vectors = info.config.params.vectors
        if isinstance(vectors, dict) and "dense" in vectors:
            collection_dim = vectors["dense"].size
            if collection_dim != self.embedder.dimension:
                raise RetrievalProviderError(
                    f"Collection '{self.collection_name}' dense dimension mismatch: "
                    f"collection has {collection_dim}, query embedder produces {self.embedder.dimension}."
                )

        metadata = info.config.metadata or {}
        collection_dense = metadata.get("dense_model_name")
        collection_sparse = metadata.get("sparse_model_name")
        if (
            collection_dense != self.embedder.dense_model_name
            or collection_sparse != self.embedder.sparse_model_name
        ):
            raise RetrievalProviderError(
                f"Collection '{self.collection_name}' embedding model mismatch: "
                f"collection uses ({collection_dense}, {collection_sparse}), "
                f"query embedder uses ({self.embedder.dense_model_name}, {self.embedder.sparse_model_name})."
            )

        self._parity_verified = True

    def retrieve(
        self,
        query: str,
        caller_groups: set[IdPGroup],
        top_k: int = 3,
    ) -> list[RetrievedChunk]:
        """Retrieve authorized candidate chunks using dense + sparse hybrid search.

        Enforces pre-inference security trimming: allowed_groups intersects
        caller_groups and status is within the retrievable lifecycle allow-list.
        Implementations must never widen caller_groups for any purpose.

        Args:
            query: Natural language query string.
            caller_groups: Set of verified caller group claims.
            top_k: Maximum number of candidate chunks to return.

        Returns:
            List of authorized RetrievedChunk objects ordered by relevance.
        """
        if not caller_groups:
            return []

        if not self._parity_verified:
            with self._parity_lock:
                if not self._parity_verified:
                    self.verify_collection_compatibility()

        try:
            # Vectorize query using dual dense and sparse channels
            dense_vectors = self.embedder.embed_dense([query])
            dense_vector = dense_vectors[0]
            sparse_batch = self.embedder.embed_sparse([query])
            sparse_indices, sparse_values = sparse_batch[0]

            # Construct deterministic pre-inference security trimming filter using explicit allow-list
            filter_clause = models.Filter(
                must=[
                    models.FieldCondition(
                        key="allowed_groups",
                        match=models.MatchAny(any=[g.value for g in caller_groups]),
                    ),
                    models.FieldCondition(
                        key="status",
                        match=models.MatchAny(
                            any=[
                                LifecycleStatus.CURRENT.value,
                                LifecycleStatus.DEPRECATED.value,
                            ]
                        ),
                    ),
                ]
            )

            # Build hybrid prefetch queries
            prefetch: list[models.Prefetch] = [
                models.Prefetch(
                    query=dense_vector,
                    using="dense",
                    filter=filter_clause,
                    limit=top_k * 2,
                )
            ]

            if sparse_indices:
                prefetch.append(
                    models.Prefetch(
                        query=models.SparseVector(
                            indices=sparse_indices,
                            values=sparse_values,
                        ),
                        using="sparse",
                        filter=filter_clause,
                        limit=top_k * 2,
                    )
                )

            query_response = self.client.query_points(
                collection_name=self.collection_name,
                prefetch=prefetch,
                query=models.FusionQuery(fusion=models.Fusion.RRF),
                limit=top_k * 2,
            )
        except Exception as exc:
            raise RetrievalProviderError(f"Qdrant retrieval query failed: {exc}") from exc

        retrieved: list[RetrievedChunk] = []
        for point in query_response.points:
            payload: dict[str, Any] = point.payload or {}
            chunk_id = str(payload.get("chunk_id", point.id))
            raw_doc_id = payload.get("doc_id")
            raw_allowed_groups = payload.get("allowed_groups")
            raw_status = payload.get("status")
            raw_department = payload.get("department")
            raw_classification = payload.get("classification")

            if (
                not isinstance(raw_doc_id, str)
                or not raw_doc_id.strip()
                or not isinstance(raw_allowed_groups, list)
                or not raw_allowed_groups
                or not isinstance(raw_status, str)
                or not isinstance(raw_department, str)
                or not isinstance(raw_classification, str)
            ):
                raise RetrievalProviderError(
                    f"Retrieved point '{chunk_id}' is missing required governance metadata"
                )

            raw_text = payload.get("text")
            if not isinstance(raw_text, str):
                raise RetrievalProviderError(
                    f"Retrieved point '{chunk_id}' is missing required text content"
                )
            text = raw_text
            score = float(point.score) if point.score is not None else 0.0

            try:
                retrieved.append(
                    RetrievedChunk(
                        chunk_id=chunk_id,
                        doc_id=raw_doc_id,
                        text=text,
                        score=score,
                        allowed_groups=[IdPGroup(str(g)) for g in raw_allowed_groups],
                        status=LifecycleStatus(raw_status),
                        department=Department(raw_department),
                        classification=Classification(raw_classification),
                    )
                )
            except ValueError as exc:
                raise RetrievalProviderError(
                    f"Retrieved point '{chunk_id}' contains invalid governance metadata: {exc}"
                ) from exc

        # Enforce lifecycle ordering before truncating to top_k so current docs are not pushed out
        return prioritize_current_evidence(retrieved)[:top_k]
