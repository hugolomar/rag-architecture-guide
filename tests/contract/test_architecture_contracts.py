"""Architectural contract tests enforcing hexagonal boundaries.

This module programmatically enforces clean hexagonal architecture contracts:
1. Cross-layer behavioral contracts must be abc.ABC classes with abstract methods.
2. Concrete adapters must explicitly inherit from their respective domain ports.

Layer boundaries and inward dependency direction are verified declaratively by
import-linter (lint-imports) per .importlinter in Stage A.
"""

import configparser
import inspect
from abc import ABC
from pathlib import Path

import pytest

from evals.adapters.mock_judge import MockSemanticJudgeAdapter
from evals.adapters.ragas_judge import RagasSemanticJudgeAdapter
from evals.ports import SemanticJudgePort
from src.adapters.ai_observability.langfuse_tracer import (
    LangfuseAIObservabilityAdapter,
    NoOpAIObservabilityAdapter,
)
from src.adapters.ai_observability.prompt_registry import (
    LangfusePromptRegistryAdapter,
    LocalFallbackPromptRegistryAdapter,
)
from src.adapters.auth.oidc_validator import OIDCValidatorAdapter
from src.adapters.embeddings.fastembed_adapter import FastEmbedAdapter
from src.adapters.generation.litellm_adapter import LiteLLMGenerationAdapter
from src.adapters.generation.mock_adapter import MockGenerationAdapter
from src.adapters.retrieval.qdrant_retrieval import QdrantRetrievalAdapter
from src.adapters.storage.qdrant_adapter import QdrantStorageAdapter
from src.domain.ports.ai_observability import AIObservabilityPort
from src.domain.ports.embeddings import EmbedderPort
from src.domain.ports.generation import GenerationPort
from src.domain.ports.identity import TokenValidatorPort
from src.domain.ports.prompt_registry import PromptRegistryPort
from src.domain.ports.retrieval import RetrievalPort
from src.domain.ports.storage import ChunkStorageWriterPort

pytestmark = pytest.mark.contract


# ==============================================================================
# Behavioral Ports Contract Tests
# ==============================================================================


@pytest.mark.parametrize(
    "port",
    [
        EmbedderPort,
        ChunkStorageWriterPort,
        TokenValidatorPort,
        RetrievalPort,
        GenerationPort,
        PromptRegistryPort,
        AIObservabilityPort,
        SemanticJudgePort,
    ],
)
def test_behavioral_ports_are_abstract_classes(port: type) -> None:
    """Verify that ports are abstract classes inheriting from abc.ABC with abstract methods."""
    assert inspect.isclass(port), f"{port} is not a class"
    assert issubclass(port, ABC), f"{port} must inherit from abc.ABC"
    assert hasattr(port, "__abstractmethods__"), f"{port} has no abstract methods"
    assert len(port.__abstractmethods__) > 0, f"{port} must declare at least one abstract method"


# ==============================================================================
# Concrete Adapter Subtyping Tests
# ==============================================================================


@pytest.mark.parametrize(
    ("adapter_cls", "port_cls"),
    [
        (FastEmbedAdapter, EmbedderPort),
        (QdrantStorageAdapter, ChunkStorageWriterPort),
        (OIDCValidatorAdapter, TokenValidatorPort),
        (QdrantRetrievalAdapter, RetrievalPort),
        (LiteLLMGenerationAdapter, GenerationPort),
        (MockGenerationAdapter, GenerationPort),
        (LangfuseAIObservabilityAdapter, AIObservabilityPort),
        (NoOpAIObservabilityAdapter, AIObservabilityPort),
        (LangfusePromptRegistryAdapter, PromptRegistryPort),
        (LocalFallbackPromptRegistryAdapter, PromptRegistryPort),
        (MockSemanticJudgeAdapter, SemanticJudgePort),
        (RagasSemanticJudgeAdapter, SemanticJudgePort),
    ],
)
def test_concrete_adapters_inherit_from_domain_ports(adapter_cls: type, port_cls: type) -> None:
    """Verify that concrete adapters explicitly inherit from domain ports (nominal subtyping)."""
    assert inspect.isclass(adapter_cls), f"{adapter_cls} is not a class"
    assert issubclass(adapter_cls, port_cls), (
        f"Architecture violation: {adapter_cls.__name__} must inherit from {port_cls.__name__}"
    )


def test_importlinter_orchestration_contract_forbids_all_concrete_adapters() -> None:
    """Verify .importlinter orchestration-isolation blocks all concrete adapter packages."""
    import configparser
    from pathlib import Path

    config = configparser.ConfigParser()
    config.read(Path(".importlinter"), encoding="utf-8")
    forbidden_raw = config.get("importlinter:contract:orchestration-isolation", "forbidden_modules")
    forbidden = {line.strip() for line in forbidden_raw.splitlines() if line.strip()}

    expected_forbidden = {
        "src.adapters.auth",
        "src.adapters.embeddings",
        "src.adapters.generation",
        "src.adapters.retrieval",
        "src.adapters.storage",
    }
    missing = expected_forbidden - forbidden
    assert not missing, (
        f".importlinter orchestration-isolation missing forbidden adapters: {sorted(missing)}"
    )


def _read_importlinter() -> configparser.ConfigParser:
    config = configparser.ConfigParser()
    config.read(Path(".importlinter"), encoding="utf-8")
    return config


def _split_lines(raw: str) -> set[str]:
    return {line.strip() for line in raw.splitlines() if line.strip()}


@pytest.mark.parametrize(
    "contract",
    [
        "domain-isolation",
        "orchestration-isolation",
        "api-boundary-isolation",
    ],
)
def test_importlinter_forbids_langfuse_outside_adapters(contract: str) -> None:
    """Verify the Langfuse SDK is blocked from domain, orchestration, and API layers."""
    config = _read_importlinter()
    forbidden = _split_lines(config.get(f"importlinter:contract:{contract}", "forbidden_modules"))
    assert "langfuse" in forbidden


@pytest.mark.parametrize("contract", ["orchestration-isolation", "api-boundary-isolation"])
def test_importlinter_forbids_ai_observability_adapters_in_upper_layers(contract: str) -> None:
    """Verify upper layers cannot import the concrete AI observability adapter package."""
    config = _read_importlinter()
    forbidden = _split_lines(config.get(f"importlinter:contract:{contract}", "forbidden_modules"))
    assert "src.adapters.ai_observability" in forbidden


def test_importlinter_adapters_cannot_import_upper_layers() -> None:
    """Verify adapters-isolation blocks adapters from importing orchestration, API, or ingestion."""
    config = _read_importlinter()
    section = "importlinter:contract:adapters-isolation"
    assert _split_lines(config.get(section, "source_modules")) == {"src.adapters"}
    assert _split_lines(config.get(section, "forbidden_modules")) == {
        "src.orchestration",
        "src.api",
        "src.ingestion",
    }


def test_importlinter_enforces_multi_root_evals_isolation() -> None:
    """Verify multi-root .importlinter isolates src from evals/ragas and evals layers internally."""
    config = _read_importlinter()
    assert _split_lines(config.get("importlinter", "root_packages")) == {"src", "evals"}

    runtime_section = "importlinter:contract:runtime-evals-isolation"
    assert _split_lines(config.get(runtime_section, "source_modules")) == {"src"}
    assert _split_lines(config.get(runtime_section, "forbidden_modules")) == {"evals", "ragas"}

    evals_orch = "importlinter:contract:evals-orchestration-isolation"
    assert _split_lines(config.get(evals_orch, "forbidden_modules")) == {
        "evals.adapters",
        "ragas",
        "litellm",
    }

    evals_adapters = "importlinter:contract:evals-adapters-isolation"
    assert _split_lines(config.get(evals_adapters, "source_modules")) == {"evals.adapters"}
    assert "evals.cli" in _split_lines(config.get(evals_adapters, "forbidden_modules"))
