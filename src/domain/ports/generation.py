"""Abstract port for model-gateway synthesis over an already assembled prompt."""

from abc import ABC, abstractmethod

from src.domain.prompts import AssembledPrompt
from src.domain.queries import GatewaySynthesisResult


class GenerationPort(ABC):
    """Abstract behavioral port for pure model-gateway synthesis transport."""

    @abstractmethod
    def generate(self, prompt: AssembledPrompt, user_id: str) -> GatewaySynthesisResult:
        """Invoke the model gateway with an already assembled governed prompt.

        Prompt selection, evidence delimiter assembly, and citation verification
        are owned by the domain and orchestration layers. Implementations only
        invoke the model, parse its structured payload, and report invocation
        telemetry (latency and token usage).

        Args:
            prompt: Assembled prompt carrying model-bound messages.
            user_id: Verified caller identifier for audit correlation.

        Returns:
            Raw synthesis with unverified citations and invocation metadata.
        """
        raise NotImplementedError
