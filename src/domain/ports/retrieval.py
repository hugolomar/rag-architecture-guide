"""Abstract port for security-trimmed hybrid retrieval."""

from abc import ABC, abstractmethod

from src.domain.enums import IdPGroup
from src.domain.queries import RetrievedChunk


class RetrievalPort(ABC):
    """Abstract behavioral port for security-trimmed hybrid vector retrieval."""

    @abstractmethod
    def retrieve(
        self,
        query: str,
        caller_groups: set[IdPGroup],
        top_k: int = 3,
    ) -> list[RetrievedChunk]:
        """Retrieve authorized candidate chunks using dense + sparse hybrid search.

        Must enforce pre-inference security trimming: allowed_groups intersects
        caller_groups and status is within the retrievable lifecycle allow-list.
        Implementations must never widen caller_groups for any purpose.

        Args:
            query: Natural language query string.
            caller_groups: Set of verified caller IdP group claims.
            top_k: Maximum number of candidate chunks to return.

        Returns:
            List of authorized RetrievedChunk objects ordered by fused relevance score.
        """
        raise NotImplementedError
