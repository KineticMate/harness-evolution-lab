"""Signed offline Slack interaction adapter for :mod:`hel.runtime.service`."""

from __future__ import annotations

import hmac
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from time import time

from hel.core.util import canonical_json, sha256_text
from hel.runtime.memory import MemoryScope
from hel.runtime.service import (
    LocalTaskService,
    ServiceRequest,
    TaskStatus,
    TaskView,
    TrustedHandler,
)


@dataclass(frozen=True, slots=True)
class SlackInteraction:
    event_id: str
    timestamp: int
    tenant_id: str
    workspace_id: str
    user_id: str
    goal: str

    def __post_init__(self) -> None:
        if not isinstance(self.timestamp, int):
            raise TypeError("timestamp must be an integer")
        values = (self.event_id, self.tenant_id, self.workspace_id, self.user_id, self.goal)
        if any(not isinstance(value, str) or not value.strip() for value in values):
            raise ValueError("interaction fields must be nonempty strings")

    @property
    def body(self) -> str:
        return canonical_json(
            {
                "event_id": self.event_id,
                "timestamp": self.timestamp,
                "tenant_id": self.tenant_id,
                "workspace_id": self.workspace_id,
                "user_id": self.user_id,
                "goal": self.goal,
            }
        )


@dataclass(frozen=True, slots=True)
class OutboundMessage:
    delivery_id: str
    task_id: str
    text: str


class OutboundStub:
    """Local idempotent delivery log. It never contacts Slack."""

    def __init__(self) -> None:
        self.messages: dict[str, OutboundMessage] = {}

    def deliver(self, message: OutboundMessage) -> OutboundMessage:
        previous = self.messages.get(message.delivery_id)
        if previous is not None:
            if previous != message:
                raise ValueError("delivery id reused with a different message")
            return previous
        self.messages[message.delivery_id] = message
        return message


class SlackAdapter:
    """Authenticate inbound events and project redacted service state to text."""

    def __init__(
        self,
        signing_secret: str,
        service: LocalTaskService,
        handler: TrustedHandler,
        *,
        agent_id: str,
        dataset_version: str,
        max_age_seconds: int = 300,
        clock: Callable[[], float] = time,
    ) -> None:
        if not isinstance(signing_secret, str) or not signing_secret:
            raise ValueError("signing_secret must be nonempty")
        if max_age_seconds < 0:
            raise ValueError("max_age_seconds must be nonnegative")
        self._secret = signing_secret.encode()
        self._service = service
        self._handler = handler
        self._agent_id = agent_id
        self._dataset_version = dataset_version
        self._max_age = max_age_seconds
        self._clock = clock
        self._scopes: dict[str, MemoryScope] = {}

    def sign(self, interaction: SlackInteraction) -> str:
        base = f"v0:{interaction.timestamp}:{interaction.body}".encode()
        return "v0=" + hmac.new(self._secret, base, sha256).hexdigest()

    def accept(self, interaction: SlackInteraction, signature: str) -> TaskView:
        expected = self.sign(interaction)
        if (
            not isinstance(signature, str)
            or not signature.isascii()
            or not hmac.compare_digest(expected, signature)
        ):
            raise PermissionError("invalid Slack signature")
        if abs(int(self._clock()) - interaction.timestamp) > self._max_age:
            raise PermissionError("stale Slack interaction")
        scope = MemoryScope(
            interaction.tenant_id,
            interaction.workspace_id,
            interaction.user_id,
            self._agent_id,
            self._dataset_version,
        )
        request = ServiceRequest(scope, f"slack:{interaction.event_id}", interaction.goal)
        view = self._service.create(request, self._handler)
        self._scopes[view.task_id] = scope
        return view

    @staticmethod
    def render(view: TaskView) -> str:
        if view.status is TaskStatus.PENDING:
            return "Request accepted and queued."
        if view.status is TaskStatus.EXECUTING:
            return "Request is being processed."
        if view.status is TaskStatus.VERIFIED:
            return "Request completed and independently verified."
        if (
            view.category == "clarification"
            and not view.reconciliation_required
            and view.status in (TaskStatus.REJECTED, TaskStatus.ESCALATED)
        ):
            return "More information is needed before work can continue."
        if view.status is TaskStatus.ESCALATED:
            return "Request needs review before it can be completed."
        if view.status is TaskStatus.CANCELLED:
            return "Request was cancelled."
        return "Work could not be verified."

    def response(self, view: TaskView, outbound: OutboundStub) -> OutboundMessage:
        scope = self._scopes.get(view.task_id)
        if scope is None or self._service.get(scope, view.task_id) != view:
            raise ValueError("unrecognized or stale service status")
        message = OutboundMessage(
            sha256_text(f"slack:{view.task_id}:{view.status.value}"),
            view.task_id,
            self.render(view),
        )
        return outbound.deliver(message)
