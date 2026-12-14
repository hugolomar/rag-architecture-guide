"""Abstract port for environment-staged governed prompt resolution."""

from abc import ABC, abstractmethod

from src.domain.prompts import GovernedPromptTemplate, PromptStage


class PromptRegistryPort(ABC):
    """Abstract behavioral port for resolving versioned prompt templates."""

    @abstractmethod
    def resolve_prompt(self, name: str, stage: PromptStage) -> GovernedPromptTemplate:
        """Resolve a validated prompt template for a stage, or the local fallback.

        Implementations must bound fetch time, protect any cache against concurrent
        access, validate the template, and never raise for registry outages so a
        prompt registry failure cannot fail a query.

        Args:
            name: Prompt name in the registry.
            stage: Environment stage label to resolve.

        Returns:
            The resolved template, tagged with its provenance.
        """
        raise NotImplementedError
