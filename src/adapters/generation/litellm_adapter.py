"""LiteLLM generation adapter acting as a pure model-gateway transport.

Implements GenerationPort by forwarding already-assembled system and user
messages to upstream model providers via in-process LiteLLM, parsing the
structured JSON synthesis payload, and reporting invocation latency and token
usage. Prompt assembly and citation verification live in domain/orchestration.
"""

import time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from src.domain.enums import BehaviorEnum
from src.domain.exceptions import GenerationProviderError
from src.domain.ports.generation import GenerationPort
from src.domain.prompts import AssembledPrompt
from src.domain.queries import (
    GatewaySynthesisResult,
    ModelCompletionStatus,
    ModelInvocationMetadata,
)


class _SynthesisPayload(BaseModel):
    """Structured output contract enforced on upstream LLM responses."""

    behavior: Literal["ground_answer", "abstain", "clarify"]
    answer: str
    cited_chunk_ids: list[str]

    model_config = ConfigDict(extra="forbid")


def _extract_provider(model_name: str) -> str:
    """Parse provider prefix from a LiteLLM model identifier."""
    if "/" in model_name:
        prefix = model_name.split("/", maxsplit=1)[0].strip()
        if prefix:
            return prefix
    return "litellm"


def _extract_usage(response: Any) -> tuple[int | None, int | None, int | None]:
    """Extract optional token counts from a LiteLLM completion response."""
    usage = getattr(response, "usage", None)
    if usage is None:
        return None, None, None
    prompt_tokens = getattr(usage, "prompt_tokens", None)
    completion_tokens = getattr(usage, "completion_tokens", None)
    total_tokens = getattr(usage, "total_tokens", None)
    return (
        prompt_tokens if isinstance(prompt_tokens, int) and prompt_tokens >= 0 else None,
        completion_tokens
        if isinstance(completion_tokens, int) and completion_tokens >= 0
        else None,
        total_tokens if isinstance(total_tokens, int) and total_tokens >= 0 else None,
    )


class LiteLLMGenerationAdapter(GenerationPort):
    """Pure model-gateway transport adapter backed by in-process LiteLLM."""

    def __init__(
        self,
        model_name: str,
        temperature: float = 0.0,
        timeout: float = 10.0,
        api_key: str | None = None,
    ) -> None:
        """Initialize the LiteLLM adapter.

        Args:
            model_name: Target model identifier formatted for LiteLLM.
            temperature: Sampling temperature (default 0.0 for deterministic grounding).
            timeout: Request timeout in seconds passed directly to LiteLLM.
            api_key: Optional provider API key passed directly to LiteLLM.
        """
        self.model_name = model_name
        self.temperature = temperature
        self.timeout = timeout
        self._api_key = api_key.strip() if api_key and api_key.strip() else None

    def warmup(self) -> None:
        """Eagerly import LiteLLM during service startup so first query avoids cold-import latency."""
        import litellm

        _ = litellm

    def generate(
        self,
        prompt: AssembledPrompt,
        user_id: str,
    ) -> GatewaySynthesisResult:
        """Invoke the model gateway with an already-assembled governed prompt.

        Args:
            prompt: Assembled prompt carrying system and user messages.
            user_id: Verified caller identifier for audit correlation.

        Returns:
            GatewaySynthesisResult containing raw behavior, answer, claimed
            chunk IDs, and invocation telemetry.

        Raises:
            TimeoutError: When the upstream model gateway exceeds the timeout budget.
            GenerationProviderError: When the model gateway fails or emits an invalid payload.
        """
        _ = user_id
        messages = [
            {"role": "system", "content": prompt.system_message},
            {"role": "user", "content": prompt.user_message},
        ]

        start_time = time.perf_counter()
        try:
            import litellm

            completion_kwargs: dict[str, Any] = {
                "model": self.model_name,
                "messages": messages,
                "temperature": self.temperature,
                "drop_params": True,
                "timeout": self.timeout,
                "num_retries": 0,
                "response_format": _SynthesisPayload,
            }
            if self._api_key is not None:
                completion_kwargs["api_key"] = self._api_key
            response: Any = litellm.completion(**completion_kwargs)
            raw_content = response.choices[0].message.content
        except TimeoutError:
            raise
        except Exception as exc:
            if type(exc).__name__ == "Timeout":
                raise TimeoutError(f"Upstream model gateway timed out: {exc}") from exc
            raise GenerationProviderError(f"Upstream model gateway failure: {exc}") from exc

        latency_ms = round((time.perf_counter() - start_time) * 1000, 3)

        if not isinstance(raw_content, str) or not raw_content.strip():
            raise GenerationProviderError(
                "Invalid structured response from model gateway: empty content"
            )

        try:
            payload = _SynthesisPayload.model_validate_json(raw_content)
        except (ValidationError, ValueError, TypeError) as exc:
            raise GenerationProviderError(
                f"Invalid structured response from model gateway: {exc}"
            ) from exc

        input_tokens, output_tokens, total_tokens = _extract_usage(response)
        invocation = ModelInvocationMetadata(
            provider=_extract_provider(self.model_name),
            model_id=self.model_name,
            latency_ms=latency_ms,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            completion_status=ModelCompletionStatus.SUCCESS,
        )

        behavior_map: dict[
            str, Literal[BehaviorEnum.GROUND_ANSWER, BehaviorEnum.ABSTAIN, BehaviorEnum.CLARIFY]
        ] = {
            "ground_answer": BehaviorEnum.GROUND_ANSWER,
            "abstain": BehaviorEnum.ABSTAIN,
            "clarify": BehaviorEnum.CLARIFY,
        }

        return GatewaySynthesisResult(
            behavior=behavior_map[payload.behavior],
            answer=payload.answer,
            cited_chunk_ids=list(payload.cited_chunk_ids),
            invocation=invocation,
        )
