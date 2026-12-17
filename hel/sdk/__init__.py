"""Supported public Python API for local, replayable HEL experiments.

Consumers should import only from :mod:`hel.sdk`; names outside this package are
implementation details. This SDK is local-first and never reads provider credentials.
"""

from hel.sdk.api import (
    SDK_VERSION,
    AdapterCapabilities,
    CapabilityError,
    EvaluationRequest,
    EvaluationResult,
    ModelUsage,
    ReplayRequest,
    adapter_capabilities,
    evaluate,
    evaluator_versions,
    evolve,
    load_dataset,
    load_harness,
    recipes,
    register_adapter,
    replay,
    report,
)
from hel.sdk.types import AgentAdapter, AgentOutput, RunRecord, ScoredRun, Span, TaskInput

__all__ = [
    "SDK_VERSION",
    "AdapterCapabilities",
    "AgentAdapter",
    "AgentOutput",
    "CapabilityError",
    "EvaluationRequest",
    "EvaluationResult",
    "ModelUsage",
    "ReplayRequest",
    "RunRecord",
    "ScoredRun",
    "Span",
    "TaskInput",
    "adapter_capabilities",
    "evaluate",
    "evaluator_versions",
    "evolve",
    "load_dataset",
    "load_harness",
    "register_adapter",
    "replay",
    "report",
    "recipes",
]
