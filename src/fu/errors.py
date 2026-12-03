"""Exit codes and the errors that carry them (ADR 0010, decision 3).

The table is an interface: the daily pipeline branches on these numbers. Changing
one is a breaking change.
"""

from __future__ import annotations

from enum import IntEnum


class ExitCode(IntEnum):
    """The process exit status of every ``fu`` command."""

    OK = 0
    ERROR = 1  # unexpected error, or a command that is not built yet
    USAGE = 2  # bad arguments
    INPUT = 3  # input data unavailable or failed validation
    OUTPUT_INVALID = 4  # an output invariant did not hold
    THRESHOLD = 5  # a diagnostic threshold was breached
    REPRODUCTION_MISMATCH = 6  # a reproduced run differs from the original


class FuError(Exception):
    """An error with a stable ``code`` string and the exit status it maps to."""

    exit_code: ExitCode = ExitCode.ERROR
    code: str = "error"

    def __init__(self, message: str, **context: object) -> None:
        super().__init__(message)
        self.message = message
        self.context = context


class UsageError(FuError):
    """The command was called wrongly (arguments that parse but do not fit together)."""

    exit_code = ExitCode.USAGE
    code = "usage"


class InputError(FuError):
    """Input data is unavailable or failed validation."""

    exit_code = ExitCode.INPUT
    code = "input_invalid"


class OutputInvariantError(FuError):
    """An output invariant did not hold; nothing should be loaded."""

    exit_code = ExitCode.OUTPUT_INVALID
    code = "output_invalid"


class ThresholdBreach(FuError):
    """A diagnostic threshold was breached."""

    exit_code = ExitCode.THRESHOLD
    code = "threshold_breached"


class ReproductionMismatch(FuError):
    """A reproduced run does not match the original within tolerance."""

    exit_code = ExitCode.REPRODUCTION_MISMATCH
    code = "reproduction_mismatch"
