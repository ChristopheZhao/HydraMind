"""Gating — deterministic checks that report facts and authorize or halt.

See ``docs/architecture/30-gating.md``. Public surface:

    GateContract     — typed declaration of what a check guards and its category
    GateEvaluator    — Protocol for runnable deterministic checks
    GateRegistry     — composes evaluators into a single GateFn

    Built-in evaluators:
        SchemaCheckEvaluator
        VerifierFeedbackEvaluator
"""

from hydramind.gating.base import (
    EvaluatorContractError,
    GateContract,
    GateEvaluator,
    GateProfile,
    GateRegistry,
)
from hydramind.gating.evaluators import (
    SchemaCheckEvaluator,
    VerifierFeedbackEvaluator,
)

__all__ = [
    "EvaluatorContractError",
    "GateContract",
    "GateEvaluator",
    "GateProfile",
    "GateRegistry",
    "SchemaCheckEvaluator",
    "VerifierFeedbackEvaluator",
]
