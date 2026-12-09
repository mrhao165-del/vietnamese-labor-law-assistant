"""Typed errors raised by deterministic calculator operations."""


class CalculatorError(ValueError):
    """Base class for expected, public calculator failures."""


class InvalidDateRangeError(CalculatorError):
    """Raised when a required end date is absent."""


class EndDateBeforeStartDateError(CalculatorError):
    """Raised when the end date is before the start date."""


class InvalidInputCombinationError(CalculatorError):
    """Raised when closed enum inputs cannot form a supported rule condition."""


class RuleNotFoundError(CalculatorError):
    """Raised when no immutable rule matches otherwise validated input."""


class RuleVersionUnavailableError(CalculatorError):
    """Raised fail-closed when no rule matches the active legal provision version/date."""

    code = "RULE_VERSION_UNAVAILABLE"

    def __init__(
        self,
        message: str,
        *,
        failure_codes: tuple[str, ...] = (),
        details: tuple[str, ...] = (),
    ) -> None:
        self.failure_codes = failure_codes
        self.details = details
        super().__init__(message)
