"""Unit tests for pure model-gateway generation adapters."""

import json
from unittest.mock import MagicMock, patch

import pytest

from src.domain.enums import BehaviorEnum, Classification, Department, IdPGroup, LifecycleStatus
from src.domain.exceptions import GenerationProviderError
from src.domain.governance import PromptBuilder
from src.domain.ports.generation import GenerationPort
from src.domain.prompts import DEFAULT_SYNTHESIS_PROMPT_TEMPLATE, AssembledPrompt
from src.domain.queries import GatewaySynthesisResult, ModelCompletionStatus, RetrievedChunk

pytestmark = pytest.mark.unit


def _make_chunk(
    *,
    chunk_id: str = "DOC-ENG-001#c0",
    doc_id: str = "DOC-ENG-001",
    text: str = "The awslogs-region option sets the CloudWatch region.",
    score: float = 0.90,
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id,
        doc_id=doc_id,
        text=text,
        score=score,
        allowed_groups=[IdPGroup.ENGINEERING_CORE],
        status=LifecycleStatus.CURRENT,
        department=Department.ENGINEERING,
        classification=Classification.INTERNAL,
    )


def _assemble(query: str, context: list[RetrievedChunk]) -> AssembledPrompt:
    return PromptBuilder.assemble(DEFAULT_SYNTHESIS_PROMPT_TEMPLATE, query, context)


@pytest.fixture
def sample_evidence() -> list[RetrievedChunk]:
    """Sample retrieved evidence chunks for testing."""
    return [
        _make_chunk(
            chunk_id="DOC-ENG-001#c0",
            text="The awslogs-region option sets the CloudWatch region.",
            score=0.92,
        ),
        _make_chunk(
            chunk_id="DOC-ENG-001#c1",
            text="The awslogs-group option specifies the log group name.",
            score=0.88,
        ),
    ]


# ==========================================
# PORT INHERITANCE & MOCK ADAPTER TESTS
# ==========================================


def test_mock_adapter_inherits_from_port() -> None:
    """Verify that MockGenerationAdapter satisfies GenerationPort."""
    from src.adapters.generation.mock_adapter import MockGenerationAdapter

    adapter = MockGenerationAdapter()
    assert isinstance(adapter, GenerationPort)


def test_mock_adapter_grounded_answer(sample_evidence: list[RetrievedChunk]) -> None:
    """Verify that MockGenerationAdapter emits raw grounded synthesis and invocation telemetry."""
    from src.adapters.generation.mock_adapter import MockGenerationAdapter

    adapter = MockGenerationAdapter()
    result = adapter.generate(
        prompt=_assemble("What options configure awslogs?", sample_evidence),
        user_id="user-123",
    )

    assert isinstance(result, GatewaySynthesisResult)
    assert result.behavior == BehaviorEnum.GROUND_ANSWER
    assert result.cited_chunk_ids == ["DOC-ENG-001#c0", "DOC-ENG-001#c1"]
    assert "awslogs-region" in result.answer
    assert result.invocation.provider == "mock"
    assert result.invocation.completion_status == ModelCompletionStatus.SUCCESS


def test_mock_adapter_empty_evidence_abstains() -> None:
    """Verify that MockGenerationAdapter abstains when no evidence is supplied."""
    from src.adapters.generation.mock_adapter import MockGenerationAdapter

    adapter = MockGenerationAdapter()
    result = adapter.generate(
        prompt=_assemble("Unknown topic query", []),
        user_id="user-123",
    )

    assert result.behavior == BehaviorEnum.ABSTAIN
    assert result.cited_chunk_ids == []


# ==========================================
# LITELLM GATEWAY TRANSPORT TESTS
# ==========================================


def test_litellm_adapter_inherits_from_port() -> None:
    """Verify that LiteLLMGenerationAdapter satisfies GenerationPort."""
    from src.adapters.generation.litellm_adapter import LiteLLMGenerationAdapter

    adapter = LiteLLMGenerationAdapter(model_name="gemini/gemini-1.5-flash")
    assert isinstance(adapter, GenerationPort)


@patch("litellm.completion")
def test_litellm_dispatches_assembled_messages_and_extracts_tokens(
    mock_completion: MagicMock,
    sample_evidence: list[RetrievedChunk],
) -> None:
    """Verify LiteLLM sends assembled system/user messages and records token/latency metadata."""
    from src.adapters.generation.litellm_adapter import LiteLLMGenerationAdapter

    payload = {
        "behavior": "ground_answer",
        "answer": "The awslogs-region option sets the CloudWatch region.",
        "cited_chunk_ids": ["DOC-ENG-001#c0"],
    }
    mock_resp = MagicMock()
    mock_resp.choices = [MagicMock(message=MagicMock(content=json.dumps(payload)))]
    mock_resp.usage = MagicMock(prompt_tokens=110, completion_tokens=25, total_tokens=135)
    mock_completion.return_value = mock_resp

    assembled = _assemble("What options configure awslogs?", sample_evidence)
    adapter = LiteLLMGenerationAdapter(model_name="gemini/gemini-3.8-flash")
    result = adapter.generate(prompt=assembled, user_id="user-123")

    assert isinstance(result, GatewaySynthesisResult)
    _, kwargs = mock_completion.call_args
    assert kwargs["messages"] == [
        {"role": "system", "content": assembled.system_message},
        {"role": "user", "content": assembled.user_message},
    ]
    assert result.behavior == BehaviorEnum.GROUND_ANSWER
    assert result.cited_chunk_ids == ["DOC-ENG-001#c0"]
    assert result.invocation.provider == "gemini"
    assert result.invocation.model_id == "gemini/gemini-3.8-flash"
    assert result.invocation.input_tokens == 110
    assert result.invocation.output_tokens == 25
    assert result.invocation.total_tokens == 135
    assert result.invocation.completion_status == ModelCompletionStatus.SUCCESS
    assert result.invocation.latency_ms >= 0.0


@patch("litellm.completion")
def test_litellm_returns_raw_abstain_and_clarify_outcomes(
    mock_completion: MagicMock,
    sample_evidence: list[RetrievedChunk],
) -> None:
    """Verify LiteLLM passes through raw abstain and clarify payloads from the model."""
    from src.adapters.generation.litellm_adapter import LiteLLMGenerationAdapter

    adapter = LiteLLMGenerationAdapter(model_name="gemini/gemini-3.8-flash")
    assembled = _assemble("What is the notification deadline?", sample_evidence)

    for behavior, answer in (
        ("abstain", "Not covered in documentation."),
        ("clarify", "Do you mean privacy or supplier policy?"),
    ):
        mock_resp = MagicMock()
        mock_resp.choices = [
            MagicMock(
                message=MagicMock(
                    content=json.dumps(
                        {"behavior": behavior, "answer": answer, "cited_chunk_ids": []}
                    )
                )
            )
        ]
        mock_resp.usage = None
        mock_completion.return_value = mock_resp

        result = adapter.generate(prompt=assembled, user_id="user-123")
        assert result.behavior.value == behavior
        assert result.answer == answer
        assert result.invocation.total_tokens is None


@patch("litellm.completion")
def test_litellm_invalid_structured_payload_raises_provider_error(
    mock_completion: MagicMock,
    sample_evidence: list[RetrievedChunk],
) -> None:
    """Verify non-JSON model output raises GenerationProviderError."""
    from src.adapters.generation.litellm_adapter import LiteLLMGenerationAdapter

    mock_resp = MagicMock()
    mock_resp.choices = [MagicMock(message=MagicMock(content="not valid json"))]
    mock_completion.return_value = mock_resp

    adapter = LiteLLMGenerationAdapter(model_name="gemini/gemini-3.8-flash")
    with pytest.raises(GenerationProviderError, match="structured response"):
        adapter.generate(
            prompt=_assemble("What options configure awslogs?", sample_evidence),
            user_id="user-123",
        )


@patch("litellm.completion")
def test_litellm_completion_enforces_timeout_and_zero_retries(
    mock_completion: MagicMock,
    sample_evidence: list[RetrievedChunk],
) -> None:
    """Verify LiteLLM calls pass explicit timeout, response_format, and num_retries=0."""
    from src.adapters.generation.litellm_adapter import LiteLLMGenerationAdapter

    payload = {
        "behavior": "ground_answer",
        "answer": "Answer text.",
        "cited_chunk_ids": ["DOC-ENG-001#c0"],
    }
    mock_resp = MagicMock()
    mock_resp.choices = [MagicMock(message=MagicMock(content=json.dumps(payload)))]
    mock_resp.usage = None
    mock_completion.return_value = mock_resp

    adapter = LiteLLMGenerationAdapter(model_name="gemini/gemini-3.8-flash", timeout=7.5)
    assembled = _assemble("What options configure awslogs?", sample_evidence)
    adapter.generate(prompt=assembled, user_id="user-123")

    _, kwargs = mock_completion.call_args
    assert kwargs["timeout"] == 7.5
    assert kwargs["num_retries"] == 0
    assert kwargs["drop_params"] is True
    assert "response_format" in kwargs

    mock_completion.side_effect = TimeoutError("Provider request timed out")
    with pytest.raises(TimeoutError, match="timed out"):
        adapter.generate(prompt=assembled, user_id="user-123")


@patch("litellm.completion")
def test_litellm_forwards_explicit_api_key_when_configured(
    mock_completion: MagicMock,
    sample_evidence: list[RetrievedChunk],
) -> None:
    """Verify explicit api_key is forwarded to LiteLLM without mutating env."""
    from src.adapters.generation.litellm_adapter import LiteLLMGenerationAdapter

    payload = {
        "behavior": "ground_answer",
        "answer": "Answer text.",
        "cited_chunk_ids": ["DOC-ENG-001#c0"],
    }
    mock_resp = MagicMock()
    mock_resp.choices = [MagicMock(message=MagicMock(content=json.dumps(payload)))]
    mock_resp.usage = None
    mock_completion.return_value = mock_resp

    adapter = LiteLLMGenerationAdapter(
        model_name="gemini/gemini-3.8-flash",
        api_key="test-key-value",
    )
    adapter.generate(
        prompt=_assemble("What options configure awslogs?", sample_evidence),
        user_id="user-123",
    )

    _, kwargs = mock_completion.call_args
    assert kwargs["api_key"] == "test-key-value"


def test_litellm_adapter_does_not_mutate_process_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify adapter initialization and warmup do not mutate process-global os.environ."""
    import os
    import sys
    from types import ModuleType

    from src.adapters.generation.litellm_adapter import LiteLLMGenerationAdapter

    dummy_litellm = ModuleType("litellm")
    monkeypatch.setitem(sys.modules, "litellm", dummy_litellm)
    monkeypatch.delenv("LITELLM_LOCAL_MODEL_COST_MAP", raising=False)

    adapter = LiteLLMGenerationAdapter(model_name="gemini/gemini-3.8-flash")
    adapter.warmup()

    assert "LITELLM_LOCAL_MODEL_COST_MAP" not in os.environ
