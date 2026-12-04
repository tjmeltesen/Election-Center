"""Review conflicts and sanitized input-validation messages."""

from services.security.submissionValidation import field_errors

__all__ = ["ReviewConflict", "field_errors"]


class ReviewConflict(ValueError):
    """The application is no longer eligible for a first decision."""
