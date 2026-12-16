"""Pytest fixtures for the evaluation suite runners.

Delegates hermetic corpus, Qdrant, and QueryOrchestrator setup to
``evals.pipeline.EvalPipelineRuntime`` so pytest runners and Phase 2 CLI runs
execute identical retrieval and synthesis logic.
"""

from collections.abc import Callable
from typing import Any

import pytest

from evals.pipeline import EvalPipelineRuntime

# Tracks queries that executed Phase 1 retrieval within the test process
_QUERIES_WITH_RETRIEVAL: set[tuple[str, str]] = set()


@pytest.fixture(scope="session")
def eval_runtime() -> EvalPipelineRuntime:
    """Session-scoped hermetic evaluation runtime backed by in-memory Qdrant."""
    return EvalPipelineRuntime()


@pytest.fixture
def retrieve_fn(
    eval_runtime: EvalPipelineRuntime,
) -> Callable[[str, str, int], dict[str, Any]]:
    """Phase 1 retrieval callable: retrieve_fn(query, user_id, top_k=3) -> dict."""

    def _retrieve(query: str, user_id: str, top_k: int = 3) -> dict[str, Any]:
        _QUERIES_WITH_RETRIEVAL.add((query, user_id))
        return eval_runtime.retrieve(query, user_id, top_k=top_k)

    return _retrieve


@pytest.fixture
def generate_fn(
    eval_runtime: EvalPipelineRuntime,
) -> Callable[[str, list[str], str], dict[str, Any]]:
    """Phase 2 deterministic generation callable: generate_fn(query, context_doc_ids, user_id) -> dict."""

    def _generate(query: str, context_doc_ids: list[str], user_id: str) -> dict[str, Any]:
        from_retrieval = (query, user_id) in _QUERIES_WITH_RETRIEVAL
        result, _, _ = eval_runtime.generate_with_context(
            query=query,
            context_doc_ids=context_doc_ids,
            user_id=user_id,
            from_retrieval=from_retrieval,
        )
        return {"answer": result.answer, "behavior": result.behavior.value}

    return _generate
