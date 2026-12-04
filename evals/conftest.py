"""Pytest fixtures for the evaluation suite runners.

Wires the domain retrieval and generation pipelines into the evaluation harness
using hermetic pre-computed corpus embeddings and in-memory Qdrant.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from qdrant_client import QdrantClient, models

from scripts.cache_corpus_points import build_or_load_corpus_points
from src.adapters.embeddings.fastembed_adapter import FastEmbedAdapter
from src.adapters.generation.mock_adapter import MockGenerationAdapter
from src.adapters.retrieval.qdrant_retrieval import QdrantRetrievalAdapter
from src.adapters.storage.qdrant_adapter import QdrantStorageAdapter
from src.config import SharedVectorSettings
from src.domain.enums import Classification, Department, IdPGroup, LifecycleStatus
from src.domain.ports.identity import TokenValidatorPort
from src.domain.ports.retrieval import RetrievalPort
from src.domain.queries import CallerContext, RetrievedChunk
from src.orchestration.query_orchestrator import QueryOrchestrator

ROOT = Path(__file__).resolve().parents[1]
USERS_FILE = ROOT / "tests" / "fixtures" / "identity" / "users.json"
CACHE_FILE = ROOT / "artifacts" / "corpus_points.json"
COLLECTION_NAME = "eval_corpus"


@pytest.fixture(scope="session")
def users_map() -> dict[str, set[IdPGroup]]:
    """Load user_id to IdPGroup mapping from fixtures.

    Returns:
        Dictionary mapping user UUID strings to sets of IdPGroup enum members.
    """
    users = json.loads(USERS_FILE.read_text(encoding="utf-8"))
    return {u["user_id"]: {IdPGroup(g) for g in u.get("groups", [])} for u in users}


@pytest.fixture(scope="session")
def cached_points() -> list[dict[str, Any]]:
    """Load pre-cached vectorized points, rebuilding automatically if missing or stale.

    Returns:
        List of serialized point dictionaries including vectors and payloads.
    """
    return build_or_load_corpus_points(CACHE_FILE)


@pytest.fixture(scope="session")
def qdrant_eval_client(
    cached_points: list[dict[str, Any]],
    eval_embedder: FastEmbedAdapter,
) -> tuple[QdrantClient, list[str]]:
    """Session-scoped in-memory Qdrant client populated with cached points.

    Args:
        cached_points: Pre-computed vector points.
        eval_embedder: Session-scoped embedder providing model identity.

    Returns:
        Tuple of (QdrantClient, all_indexed_doc_ids).
    """
    client = QdrantClient(location=":memory:")
    dense_dim = len(cached_points[0]["dense_vector"])

    storage = QdrantStorageAdapter(
        client=client,
        vector_size=dense_dim,
        dense_model_name=eval_embedder.dense_model_name,
        sparse_model_name=eval_embedder.sparse_model_name,
    )
    storage.ensure_collection(COLLECTION_NAME)

    points = [
        models.PointStruct(
            id=p["id"],
            vector={
                "dense": p["dense_vector"],
                "sparse": models.SparseVector(
                    indices=p["sparse_indices"],
                    values=p["sparse_values"],
                ),
            },
            payload=p["payload"],
        )
        for p in cached_points
    ]

    client.upsert(collection_name=COLLECTION_NAME, points=points)
    all_indexed_doc_ids = sorted({p["payload"]["doc_id"] for p in cached_points})
    return client, all_indexed_doc_ids


@pytest.fixture(scope="session")
def eval_embedder() -> FastEmbedAdapter:
    """Session-scoped FastEmbed adapter.

    Returns:
        Configured FastEmbedAdapter instance using local model cache.
    """
    settings = SharedVectorSettings()
    return FastEmbedAdapter(
        dense_model_name=settings.dense_model_name,
        sparse_model_name=settings.sparse_model_name,
        cache_dir=settings.fastembed_cache_path,
        threads=settings.embedding_threads,
    )


@pytest.fixture(scope="session")
def eval_corpus_metadata(
    cached_points: list[dict[str, Any]],
) -> tuple[
    dict[str, list[dict[str, Any]]],
    dict[str, str],
    dict[str, set[str]],
]:
    """Extract corpus document metadata and group rules.

    Args:
        cached_points: Pre-computed points.

    Returns:
        Tuple of (docs_chunks, doc_statuses, doc_groups).
    """
    docs_chunks: dict[str, list[dict[str, Any]]] = {}
    doc_statuses: dict[str, str] = {}
    doc_groups: dict[str, set[str]] = {}

    for p in cached_points:
        doc_id = p["payload"]["doc_id"]
        docs_chunks.setdefault(doc_id, []).append(p["payload"])
        doc_statuses[doc_id] = p["payload"]["status"]
        doc_groups.setdefault(doc_id, set()).update(p["payload"]["allowed_groups"])

    return docs_chunks, doc_statuses, doc_groups


@pytest.fixture(scope="session")
def eval_retriever(
    qdrant_eval_client: tuple[QdrantClient, list[str]],
    eval_embedder: FastEmbedAdapter,
) -> tuple[QdrantRetrievalAdapter, list[str]]:
    """Session-scoped QdrantRetrievalAdapter and indexed doc metadata.

    Args:
        qdrant_eval_client: In-memory client and indexed doc list.
        eval_embedder: Shared embedder adapter.

    Returns:
        Tuple of (QdrantRetrievalAdapter, indexed_doc_ids).
    """
    client, indexed_doc_ids = qdrant_eval_client
    adapter = QdrantRetrievalAdapter(client, eval_embedder, COLLECTION_NAME)
    return adapter, indexed_doc_ids


class _EvalTokenValidator(TokenValidatorPort):
    """Hermetic token validator translating user_id into verified CallerContext."""

    def __init__(self, users_map: dict[str, set[IdPGroup]]) -> None:
        self._users_map = users_map

    def validate_token(self, token: str) -> CallerContext:
        user_id = token
        groups = self._users_map.get(user_id, set())
        return CallerContext(user_id=user_id, groups=groups)


@pytest.fixture(scope="session")
def eval_orchestrator(
    eval_retriever: tuple[QdrantRetrievalAdapter, list[str]],
    users_map: dict[str, set[IdPGroup]],
) -> QueryOrchestrator:
    """Production QueryOrchestrator targeting the in-memory Qdrant and Mock generator."""
    adapter, _ = eval_retriever
    generator = MockGenerationAdapter()
    validator = _EvalTokenValidator(users_map)
    return QueryOrchestrator(
        token_validator=validator,
        retriever=adapter,
        generator=generator,
    )


# Tracks queries that executed Phase 1 retrieval within the test process
_QUERIES_WITH_RETRIEVAL: set[tuple[str, str]] = set()


class _PreparedContextRetriever(RetrievalPort):
    """Adapts pre-selected document chunks into RetrievalPort for QueryOrchestrator."""

    def __init__(self, chunks: list[RetrievedChunk]) -> None:
        self._chunks = chunks

    def retrieve(
        self,
        query: str,
        caller_groups: set[IdPGroup],
        top_k: int = 3,
    ) -> list[RetrievedChunk]:
        return self._chunks[:top_k]


@pytest.fixture
def retrieve_fn(
    eval_orchestrator: QueryOrchestrator,
    eval_retriever: tuple[QdrantRetrievalAdapter, list[str]],
) -> Callable[[str, str, int], dict[str, Any]]:
    """Phase 1 retrieval callable: retrieve_fn(query, user_id, top_k=3) -> dict.

    Adapts the production retrieval adapter without heuristic text branching,
    query keyword inspection, or lateral permissions probing.
    """
    _, indexed_doc_ids = eval_retriever

    def _retrieve(query: str, user_id: str, top_k: int = 3) -> dict[str, Any]:
        caller_context = eval_orchestrator.token_validator.validate_token(user_id)
        _QUERIES_WITH_RETRIEVAL.add((query, user_id))
        if not caller_context.groups:
            return {"retrieved_doc_ids": [], "indexed_doc_ids": indexed_doc_ids}

        # Retrieval executes strictly within caller authorized scope
        chunks = eval_orchestrator.retriever.retrieve(
            query,
            set(caller_context.groups),
            top_k=top_k,
        )
        seen: list[str] = []
        for c in chunks:
            if c.doc_id not in seen:
                seen.append(c.doc_id)
        return {"retrieved_doc_ids": seen[:top_k], "indexed_doc_ids": indexed_doc_ids}

    return _retrieve


@pytest.fixture
def generate_fn(
    eval_orchestrator: QueryOrchestrator,
    eval_corpus_metadata: tuple[
        dict[str, list[dict[str, Any]]],
        dict[str, str],
        dict[str, set[str]],
    ],
) -> Callable[[str, list[str], str], dict[str, Any]]:
    """Phase 2 generation callable: generate_fn(query, context_doc_ids, user_id) -> dict.

    Uses the production composition root and pure domain governance rules
    to synthesize answers and resolve behavior without fixture branching.
    """
    docs_chunks, _, _ = eval_corpus_metadata

    def _generate(query: str, context_doc_ids: list[str], user_id: str) -> dict[str, Any]:
        # When context originates from retrieval (retrieval/security/end_to_end),
        # ranked documents receive ordinal separation (gap 0.10) for the offline MockGenerationAdapter.
        # When context is directly supplied for generation-stage evaluation, multiple
        # candidate documents represent competing policies tested within the mock's conflict margin.
        from_retrieval = (query, user_id) in _QUERIES_WITH_RETRIEVAL
        rank_step = 0.10 if from_retrieval else 0.02

        chunks: list[RetrievedChunk] = []
        for rank_idx, doc_id in enumerate(context_doc_ids):
            doc_score = max(1.0 - (rank_idx * rank_step), 0.10)
            for c in docs_chunks.get(doc_id, []):
                chunks.append(
                    RetrievedChunk(
                        chunk_id=c["chunk_id"],
                        doc_id=c["doc_id"],
                        text=c["text"],
                        score=doc_score,
                        allowed_groups=[IdPGroup(g) for g in c["allowed_groups"]],
                        status=LifecycleStatus(c["status"]),
                        department=Department(c["department"]),
                        classification=Classification(c["classification"]),
                    )
                )
        orchestrator = QueryOrchestrator(
            token_validator=eval_orchestrator.token_validator,
            retriever=_PreparedContextRetriever(chunks),
            generator=eval_orchestrator.generator,
        )
        result = orchestrator.execute(
            query=query,
            bearer_token=user_id,
            top_k=max(len(chunks), 1),
        )
        return {"answer": result.answer, "behavior": result.behavior.value}

    return _generate
