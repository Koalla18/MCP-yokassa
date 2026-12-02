"""Domain-level error hierarchy independent of HTTP, SQLite, MCP, or LLM transports."""


class DomainError(Exception):
    """Base error for business rule and state invariants."""

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.message = message
        self.code = code or self.__class__.__name__


class ValidationDomainError(DomainError):
    """Input violates domain structure or invariants."""


class NotFoundError(DomainError):
    """Requested scoped entity, workspace, case, or action does not exist."""


class ConflictError(DomainError):
    """State conflict, stale version, or concurrent claim blocks the operation."""


class PolicyViolationError(ConflictError):
    """Business policy or financial safety invariant forbids the requested action."""


class UnauthorizedActorError(DomainError):
    """Operator principal does not own the targeted approval or session."""


class PermissionDeniedError(DomainError):
    """Current environment or configuration forbids the requested operation."""


class ExternalGatewayUnavailableError(DomainError):
    """External payment or data provider failed to deliver a complete, verified response."""
