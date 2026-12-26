"""Adapter contract: everything HEL needs to know about one kind of agent.

The core never imports a framework. An adapter supplies the agent itself, its
fixture-backed tools, static validation of harness files and, optionally, failure
diagnostics. Adapters are synchronous on purpose: paired evaluation of a
deterministic executor does not need an event loop, and a framework adapter that is
async internally can wrap itself.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol

from hel.control.spend import SpendLimitReached
from hel.core.harness import Harness
from hel.core.types import AgentOutput, Failure, ScoredRun, Span, TaskInput
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import Tool, ToolGateway
from hel.twin.world import World


class ServiceFailure(RuntimeError):
    """A service that the agent needs did not work, so the run says nothing about the agent.

    An adapter raises it, usually through ``service_call``. HEL runs such a sample again. Every
    other exception is a failure of the agent and stays in the sample.
    """


# The provider answered, and rejected what the agent sent.
REJECTED_REQUEST = (400, 413, 422)
# Anthropic also answers 400 when the account has no credit left or reached its spend limit.
ACCOUNT_LIMIT = ("credit balance", "usage limits")


def is_rejected_request(status_code: object, text: str) -> bool:
    """Whether the provider refused what the agent sent, and not the account."""
    refused_account = any(limit in text.lower() for limit in ACCOUNT_LIMIT)
    return status_code in REJECTED_REQUEST and not refused_account


@contextmanager
def service_call(*answered: type[Exception]) -> Iterator[None]:
    """Put this around the call of a model provider and nothing else.

    A rejected request, such as a prompt that is too long, is a failure of the agent. So are the
    errors in ``answered``, with which a client says that the model gave an unusable answer.
    Everything else is a failure of the service: a timeout, a rate limit, a missing key or package.
    A reached spend cap passes unchanged, because it must stop the caller.
    """
    try:
        yield
    except (ServiceFailure, SpendLimitReached):
        raise
    except Exception as exc:
        if isinstance(exc, answered):
            raise
        if is_rejected_request(getattr(exc, "status_code", None), str(exc)):
            raise
        raise ServiceFailure(f"{type(exc).__name__}: {exc}") from exc


class AgentAdapter(Protocol):
    agent_id: str
    stateful: bool  # writes also require a per-run world
    deterministic: bool  # False: one run is one sample; reports say so
    repeats: int  # runs per task in a comparison; >1 averages out run-to-run noise
    max_workers: int  # tasks evaluated concurrently (model-backed agents are I/O bound)

    def validate(self, harness: Harness) -> list[str]:
        """Static checks on harness files. Returns human-readable errors."""

    def tools(self, fixture_dir: Path, world: World | None = None) -> dict[str, Tool]:
        """Tools for one run. Stateful adapters bind them to ``world``, a fresh copy of
        the scenario's simulated world; stateless adapters ignore it."""

    def fixture_sha(self, fixture_dir: Path) -> str: ...

    def run(
        self, task: TaskInput, harness: Harness, gateway: ToolGateway, recorder: TraceRecorder
    ) -> AgentOutput: ...

    def diagnose(self, scored: ScoredRun, spans: list[Span], fixture_dir: Path) -> Failure | None:
        """Classify a failed run into the failure taxonomy, with compact evidence."""

    def artifact_hints(self) -> dict[str, list[str]]:
        """failure category -> harness files most likely responsible."""


_REGISTRY: dict[str, AgentAdapter] = {}


def register(adapter: AgentAdapter) -> None:
    _REGISTRY[adapter.agent_id] = adapter


def get_adapter(agent_id: str) -> AgentAdapter:
    if agent_id not in _REGISTRY:
        import hel.adapters  # noqa: F401  (registers built-in adapters)
    if agent_id not in _REGISTRY:
        raise KeyError(f"unknown adapter {agent_id!r}; known: {sorted(_REGISTRY)}")
    return _REGISTRY[agent_id]
