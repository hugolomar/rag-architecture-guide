"""Operational exceptions for the Phase 2 semantic evaluation subsystem."""

from evals.models import SemanticErrorCategory


class SemanticJudgeOperationalError(Exception):
    """Raised when a semantic judge or evaluation provider fails operationally.

    Attributes:
        category: Closed operational error category for exit-code and report mapping.
        diagnostic: Credential-scrubbed diagnostic message safe for logs and artifacts.
    """

    def __init__(self, category: SemanticErrorCategory, diagnostic: str) -> None:
        """Initialize the operational error with a closed category and scrubbed message.

        Args:
            category: Closed error taxonomy member.
            diagnostic: Actionable, credential-scrubbed diagnostic string.
        """
        super().__init__(diagnostic)
        self.category = category
        self.diagnostic = diagnostic
