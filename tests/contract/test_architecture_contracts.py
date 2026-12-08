"""Architectural contract tests enforcing hexagonal boundaries.

This module programmatically enforces clean hexagonal architecture contracts:
1. Cross-layer behavioral contracts must be abc.ABC classes with abstract methods.
2. Concrete adapters must explicitly inherit from their respective domain ports.

Layer boundaries and inward dependency direction are verified declaratively by
import-linter (lint-imports) per .importlinter in Stage A.
"""

import inspect
from abc import ABC

import pytest

from src.adapters.auth.oidc_validator import OIDCValidatorAdapter
from src.adapters.embeddings.fastembed_adapter import FastEmbedAdapter
from src.adapters.generation.litellm_adapter import LiteLLMGenerationAdapter
from src.adapters.generation.mock_adapter import MockGenerationAdapter
from src.adapters.retrieval.qdrant_retrieval import QdrantRetrievalAdapter
from src.adapters.storage.qdrant_adapter import QdrantStorageAdapter
from src.domain.ports.embeddings import EmbedderPort
from src.domain.ports.generation import GenerationPort
from src.domain.ports.identity import TokenValidatorPort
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
