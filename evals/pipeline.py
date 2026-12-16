"""Shared hermetic corpus and orchestrator runtime for pytest and CLI evaluations.

Centralizes in-memory Qdrant population, FastEmbed initialization, user-group
fixtures, and QueryOrchestrator execution so deterministic pytest runners and
Phase 2 semantic CLI runs execute identical retrieval and synthesis logic.
"""

import json
import uuid
from pathlib import Path
from typing import Any

from qdrant_client import QdrantClient, models

from evals.models import JudgeContextChunk
from scripts.cache_corpus_points import build_or_load_corpus_points
from src.adapters.embeddings.fastembed_adapter import FastEmbedAdapter
from src.adapters.generation.mock_adapter import MockGenerationAdapter
from src.adapters.retrieval.qdrant_retrieval import QdrantRetrievalAdapter
from src.adapters.storage.qdrant_adapter import QdrantStorageAdapter
from src.config import SharedVectorSettings
from src.domain.enums import Classification, Department, IdPGroup, LifecycleStatus
from src.domain.governance import prioritize_current_evidence
from src.domain.ports.ai_observability import AIObservabilityPort
from src.domain.ports.generation import GenerationPort
from src.domain.ports.identity import TokenValidatorPort
from src.domain.ports.retrieval import RetrievalPort
from src.domain.queries import CallerContext, GenerationResult, RetrievedChunk
from src.orchestration.query_orchestrator import QueryOrchestrator

ROOT = Path(__file__).resolve().parents[1]
USERS_FILE = ROOT / "tests" / "fixtures" / "identity" / "users.json"
CACHE_FILE = ROOT / "artifacts" / "corpus_points.json"
COLLECTION_NAME = "eval_corpus"


class EvalTokenValidator(TokenValidatorPort):
    """Hermetic token validator translating user_id into verified CallerContext."""

    def __init__(self, users_map: dict[str, set[IdPGroup]]) -> None:
        """Initialize validator with user_id to IdPGroup mapping.

        Args:
            users_map: Mapping from opaque user UUID to authorized group set.
        """
        self._users_map = users_map

    def validate_token(self, token: str) -> CallerContext:
        """Resolve a user identifier token into CallerContext.

        Args:
            token: User identifier string from an evaluation case.

        Returns:
            CallerContext with the user's cataloged groups.
        """
        groups = self._users_map.get(token, set())
        return CallerContext(user_id=token, groups=groups)


class PreparedContextRetriever(RetrievalPort):
    """Adapts pre-selected document chunks into RetrievalPort for QueryOrchestrator."""

    def __init__(self, chunks: list[RetrievedChunk]) -> None:
        """Initialize retriever with pre-ranked authorized chunks.

        Args:
            chunks: Ordered candidate chunks supplied to synthesis.
        """
        self._chunks = chunks

    def retrieve(
        self,
        query: str,
        caller_groups: set[IdPGroup],
        top_k: int = 3,
    ) -> list[RetrievedChunk]:
        """Return pre-selected chunks bounded by top_k.

        Args:
            query: Unused query string.
            caller_groups: Unused caller group set (already trimmed).
            top_k: Maximum number of chunks to return.

        Returns:
            Slice of pre-selected RetrievedChunk instances.
        """
        _ = (query, caller_groups)
        return self._chunks[:top_k]


def load_users_map(users_file: Path = USERS_FILE) -> dict[str, set[IdPGroup]]:
    """Load user_id to IdPGroup mapping from identity fixtures.

    Args:
        users_file: Path to the identity catalog JSON file.

    Returns:
        Dictionary mapping user UUID strings to sets of IdPGroup members.
    """
    users = json.loads(users_file.read_text(encoding="utf-8"))
    return {u["user_id"]: {IdPGroup(g) for g in u.get("groups", [])} for u in users}


def build_eval_embedder() -> FastEmbedAdapter:
    """Create the session-scoped FastEmbedAdapter using shared vector settings.

    Returns:
        Configured FastEmbedAdapter backed by local model cache.
    """
    settings = SharedVectorSettings()
    return FastEmbedAdapter(
        dense_model_name=settings.dense_model_name,
        sparse_model_name=settings.sparse_model_name,
        cache_dir=settings.fastembed_cache_path,
        threads=settings.embedding_threads,
    )


class EvalPipelineRuntime:
    """Hermetic in-memory retrieval and synthesis runtime shared by pytest and CLI."""

    def __init__(
        self,
        *,
        generator: GenerationPort | None = None,
        embedder: FastEmbedAdapter | None = None,
        ai_observer: AIObservabilityPort | None = None,
        emit_trace_ids: bool = False,
        users_file: Path = USERS_FILE,
        cache_file: Path = CACHE_FILE,
    ) -> None:
        """Initialize the in-memory Qdrant corpus and query orchestrator.

        Args:
            generator: GenerationPort implementation (defaults to MockGenerationAdapter).
            embedder: Optional pre-built FastEmbedAdapter to reuse across runs.
            ai_observer: Optional AIObservabilityPort for live trace export.
            emit_trace_ids: Whether to generate 32-hex trace IDs per case execution.
            users_file: Path to identity fixtures JSON.
            cache_file: Path to pre-computed corpus vector points JSON.
        """
        self.users_map = load_users_map(users_file)
        self.embedder = embedder or build_eval_embedder()
        self.cached_points = build_or_load_corpus_points(cache_file)
        self.generator: GenerationPort = generator or MockGenerationAdapter()
        self.ai_observer = ai_observer
        self.emit_trace_ids = emit_trace_ids or (ai_observer is not None)

        self.docs_chunks: dict[str, list[dict[str, Any]]] = {}
        self.doc_statuses: dict[str, str] = {}
        self.doc_groups: dict[str, set[str]] = {}
        for point in self.cached_points:
            payload = point["payload"]
            doc_id = payload["doc_id"]
            self.docs_chunks.setdefault(doc_id, []).append(payload)
            self.doc_statuses[doc_id] = payload["status"]
            self.doc_groups.setdefault(doc_id, set()).update(payload["allowed_groups"])

        self.client = QdrantClient(location=":memory:")
        dense_dim = len(self.cached_points[0]["dense_vector"])
        storage = QdrantStorageAdapter(
            client=self.client,
            vector_size=dense_dim,
            dense_model_name=self.embedder.dense_model_name,
            sparse_model_name=self.embedder.sparse_model_name,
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
            for p in self.cached_points
        ]
        self.client.upsert(collection_name=COLLECTION_NAME, points=points)
        self.indexed_doc_ids = sorted({p["payload"]["doc_id"] for p in self.cached_points})
        self.retriever = QdrantRetrievalAdapter(self.client, self.embedder, COLLECTION_NAME)
        self.token_validator = EvalTokenValidator(self.users_map)
        self.orchestrator = QueryOrchestrator(
            token_validator=self.token_validator,
            retriever=self.retriever,
            generator=self.generator,
            ai_observer=self.ai_observer,
        )

    def retrieve(self, query: str, user_id: str, top_k: int = 3) -> dict[str, Any]:
        """Execute security-trimmed retrieval for one evaluation case.

        Args:
            query: Natural language query string.
            user_id: Caller UUID string.
            top_k: Maximum candidate documents to return.

        Returns:
            Dictionary with ``retrieved_doc_ids`` and ``indexed_doc_ids``.
        """
        caller_context = self.token_validator.validate_token(user_id)
        if not caller_context.groups:
            return {"retrieved_doc_ids": [], "indexed_doc_ids": self.indexed_doc_ids}
        chunks = self.retriever.retrieve(query, set(caller_context.groups), top_k=top_k)
        seen: list[str] = []
        for chunk in chunks:
            if chunk.doc_id not in seen:
                seen.append(chunk.doc_id)
        return {"retrieved_doc_ids": seen[:top_k], "indexed_doc_ids": self.indexed_doc_ids}

    def generate_with_context(
        self,
        *,
        query: str,
        context_doc_ids: list[str],
        user_id: str,
        from_retrieval: bool,
        request_id: str = "eval",
    ) -> tuple[GenerationResult, tuple[JudgeContextChunk, ...], str | None]:
        """Run synthesis over prepared document chunks and return full structured context.

        Args:
            query: Natural language query string.
            context_doc_ids: Ordered document IDs supplied as synthesis context.
            user_id: Caller UUID string.
            from_retrieval: True when context originated from Phase 1 retrieval.
            request_id: Correlation identifier propagated to QueryOrchestrator.

        Returns:
            Tuple of ``(GenerationResult, prioritized JudgeContextChunks, optional 32-hex trace_id)``.
        """
        rank_step = 0.10 if from_retrieval else 0.02
        chunks: list[RetrievedChunk] = []
        for rank_idx, doc_id in enumerate(context_doc_ids):
            doc_score = max(1.0 - (rank_idx * rank_step), 0.10)
            for payload in self.docs_chunks.get(doc_id, []):
                chunks.append(
                    RetrievedChunk(
                        chunk_id=payload["chunk_id"],
                        doc_id=payload["doc_id"],
                        text=payload["text"],
                        score=doc_score,
                        allowed_groups=[IdPGroup(g) for g in payload["allowed_groups"]],
                        status=LifecycleStatus(payload["status"]),
                        department=Department(payload["department"]),
                        classification=Classification(payload["classification"]),
                    )
                )

        prioritized = prioritize_current_evidence(chunks)
        judge_contexts = tuple(
            JudgeContextChunk(chunk_id=c.chunk_id, doc_id=c.doc_id, text=c.text)
            for c in prioritized
        )
        trace_id = uuid.uuid4().hex if self.emit_trace_ids else None
        orchestrator = QueryOrchestrator(
            token_validator=self.token_validator,
            retriever=PreparedContextRetriever(chunks),
            generator=self.generator,
            ai_observer=self.ai_observer,
        )
        result, _ = orchestrator.execute_with_context(
            query=query,
            bearer_token=user_id,
            top_k=max(len(chunks), 1),
            trace_id=trace_id or "",
            request_id=request_id,
        )
        return result, judge_contexts, trace_id
