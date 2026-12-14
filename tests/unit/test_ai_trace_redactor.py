"""Unit tests for pre-export semantic AI trace redaction."""

import pytest

from src.adapters.ai_observability.redaction import AITraceRedactor
from src.domain.ai_traces import QueryRewriteArtifact, RetrievedChunkTraceItem, SemanticQueryTrace
from src.domain.enums import BehaviorEnum, Classification, Department, LifecycleStatus
from src.domain.queries import ModelCompletionStatus, ModelInvocationMetadata

pytestmark = pytest.mark.unit


def _build_trace(
    *,
    query_text: str = "What is the policy?",
    response_answer: str = "Here is the policy.",
    system_prompt: str | None = "System prompt.",
    user_prompt: str | None = "Question: What is the policy?",
    rewrite_query: str | None = None,
) -> SemanticQueryTrace:
    rewrite = (
        QueryRewriteArtifact(
            original_query=query_text,
            rewritten_query=rewrite_query,
            strategy="expand",
        )
        if rewrite_query is not None
        else None
    )
    return SemanticQueryTrace(
        trace_id="0123456789abcdef0123456789abcdef",
        request_id="req-123",
        user_id="user-sub-1",
        query_text=query_text,
        rewrite_artifact=rewrite,
        retrieved_chunks=[
            RetrievedChunkTraceItem(
                doc_id="DOC-ENG-001",
                chunk_id="DOC-ENG-001#c0",
                rank=1,
                score=0.9,
                status=LifecycleStatus.CURRENT,
                department=Department.ENGINEERING,
                classification=Classification.INTERNAL,
            )
        ],
        audit_events=[],
        assembled_system_prompt=system_prompt,
        assembled_user_prompt=user_prompt,
        model_invocation=ModelInvocationMetadata(
            provider="gemini",
            model_id="gemini/gemini-3.8-flash",
            latency_ms=10.0,
            completion_status=ModelCompletionStatus.SUCCESS,
        ),
        response_answer=response_answer,
        cited_chunk_ids=["DOC-ENG-001#c0"],
        behavior=BehaviorEnum.GROUND_ANSWER,
        total_latency_ms=15.0,
    )


# ==========================================
# SECRET, CREDENTIAL & EMAIL SCRUBBING
# ==========================================


@pytest.mark.parametrize(
    ("raw_text", "secret_fragment", "expected_marker"),
    [
        (
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc.xyz",
            "eyJhbGciOiJIUzI1NiJ9",
            "Bearer [REDACTED]",
        ),
        ("https://host/api?api_key=my-secret-key-999&x=1", "my-secret-key-999", "[REDACTED]"),
        ("https://host/api?foo=1&key=other-key-777", "other-key-777", "[REDACTED]"),
        ("x-api-key: sk-prod-12345", "sk-prod-12345", "[REDACTED]"),
        ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz", "[REDACTED]"),
        ("password=supersecretpass&user=alice", "supersecretpass", "[REDACTED]"),
        (
            "Contact alice.smith@enterprise.com for access.",
            "alice.smith@enterprise.com",
            "[REDACTED_EMAIL]",
        ),
    ],
)
def test_redactor_scrubs_default_secrets_and_emails(
    raw_text: str,
    secret_fragment: str,
    expected_marker: str,
) -> None:
    """Default redactor removes Bearer tokens, keys, passwords, and email addresses."""
    redactor = AITraceRedactor()
    scrubbed = redactor.scrub_text(raw_text)

    assert secret_fragment not in scrubbed
    assert expected_marker in scrubbed


def test_redactor_applies_custom_regex_patterns() -> None:
    """Custom semicolon-separated regex patterns scrub configured sensitive tokens."""
    redactor = AITraceRedactor(custom_patterns_raw=r"PROJ-\d{4};INTERNAL-[A-Z]+")
    scrubbed = redactor.scrub_text("Check PROJ-4821 and INTERNAL-OMEGA now.")

    assert "PROJ-4821" not in scrubbed
    assert "INTERNAL-OMEGA" not in scrubbed
    assert scrubbed.count("[REDACTED_CUSTOM]") == 2


def test_redactor_fails_loud_on_invalid_custom_regex() -> None:
    """Invalid custom regex patterns fail loudly at initialization."""
    with pytest.raises(ValueError, match="Invalid custom redaction regex"):
        AITraceRedactor(custom_patterns_raw="[unclosed-group")


# ==========================================
# RECURSIVE TRACE SCRUBBING
# ==========================================


def test_redactor_scrubs_all_text_fields_on_semantic_trace() -> None:
    """scrub_trace sanitizes query, rewrite, prompts, and response answer."""
    redactor = AITraceRedactor(custom_patterns_raw=r"CONF-\d{3}")
    raw_trace = _build_trace(
        query_text="Help alice@example.com with Bearer tok123 and CONF-999",
        rewrite_query="rewritten alice@example.com CONF-999",
        system_prompt="System api_key=abc123",
        user_prompt="Question: Help alice@example.com with Bearer tok123",
        response_answer="Reply to alice@example.com about CONF-999",
    )

    clean = redactor.scrub_trace(raw_trace)
    assert "alice@example.com" not in clean.query_text
    assert "tok123" not in clean.query_text
    assert "CONF-999" not in clean.query_text
    assert "[REDACTED_EMAIL]" in clean.query_text
    assert "[REDACTED_CUSTOM]" in clean.query_text
    assert clean.rewrite_artifact is not None
    assert "alice@example.com" not in clean.rewrite_artifact.rewritten_query
    assert clean.assembled_system_prompt is not None
    assert "abc123" not in clean.assembled_system_prompt
    assert clean.assembled_user_prompt is not None
    assert "tok123" not in clean.assembled_user_prompt
    assert "CONF-999" not in clean.response_answer
