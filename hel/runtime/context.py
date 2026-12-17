"""Deterministic, attributable context selection for bounded agent runs.

No clock is read here. Callers supply ``as_of`` when expiry matters, keeping a
recorded run replayable. The token counter is injected so a model adapter can
use its own tokenizer without changing selection semantics.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from html import escape
from typing import Literal

from hel.core.util import canonical_json, sha256_text

Trust = Literal["trusted", "untrusted"]
TokenCounter = Callable[[str], int]


class ContextBudgetError(ValueError):
    """Raised when mandatory context cannot fit inside a configured budget."""


class ContextExpiryError(ValueError):
    """Raised when required context has expired at the declared run time."""


class ContextTemporalError(ValueError):
    """Raised when context has no declared clock or comes from its future."""


class ContextTrustError(ValueError):
    """Raised when mandatory context violates the declared trust policy."""


@dataclass(frozen=True)
class ContextBudget:
    """Independent character and model-token limits for one context window."""

    max_chars: int
    max_tokens: int | None = None

    def __post_init__(self) -> None:
        if type(self.max_chars) is not int or self.max_chars < 1:
            raise ValueError("context max_chars must be a positive integer")
        if self.max_tokens is not None and (
            type(self.max_tokens) is not int or self.max_tokens < 1
        ):
            raise ValueError("context max_tokens must be a positive integer or None")


@dataclass(frozen=True)
class ContextItem:
    """One indivisible input with source, trust and lifetime provenance."""

    item_id: str
    content: str
    source: str
    trust: Trust
    priority: int = 0
    created_at: int | None = None
    expires_at: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.item_id, str) or not self.item_id.strip():
            raise ValueError("context item_id must not be empty")
        if not isinstance(self.source, str) or not self.source.strip():
            raise ValueError("context source must not be empty")
        if not isinstance(self.content, str):
            raise TypeError("context content must be a string")
        if self.trust not in ("trusted", "untrusted"):
            raise ValueError("context trust must be 'trusted' or 'untrusted'")
        if type(self.priority) is not int:
            raise TypeError("context priority must be an integer")
        for field, value in (("created_at", self.created_at), ("expires_at", self.expires_at)):
            if value is not None and type(value) is not int:
                raise TypeError(f"context {field} must be an integer or None")
        if (
            self.created_at is not None
            and self.expires_at is not None
            and self.expires_at < self.created_at
        ):
            raise ValueError("context expires_at must not predate created_at")

    @property
    def char_count(self) -> int:
        return len(self.content)

    @property
    def rendered_char_count(self) -> int:
        return len(escape(self.content, quote=False))

    @property
    def content_sha256(self) -> str:
        return sha256_text(self.content)

    @property
    def source_sha256(self) -> str:
        return sha256_text(self.source)

    def expired_at(self, as_of: int | None) -> bool:
        return as_of is not None and self.expires_at is not None and self.expires_at <= as_of


@dataclass(frozen=True)
class ContextRecord:
    """One auditable include or omission decision."""

    item_id: str
    source: str
    source_sha256: str
    trust: Trust
    char_count: int
    token_count: int
    priority: int
    created_at: int | None
    expires_at: int | None
    reason: str
    content_sha256: str


@dataclass(frozen=True)
class ContextAssembly:
    """A complete selection result which can be persisted next to a run trace."""

    budget: ContextBudget
    token_counter_id: str
    as_of: int | None
    used_chars: int
    used_tokens: int
    trusted: tuple[ContextItem, ...]
    untrusted: tuple[ContextItem, ...]
    included: tuple[ContextRecord, ...]
    omitted: tuple[ContextRecord, ...]

    @property
    def remaining_chars(self) -> int:
        return self.budget.max_chars - self.used_chars

    @property
    def remaining_tokens(self) -> int | None:
        if self.budget.max_tokens is None:
            return None
        return self.budget.max_tokens - self.used_tokens

    @property
    def rendered_sha256(self) -> str:
        return sha256_text(self.render())

    def manifest(self) -> dict[str, object]:
        """Return a JSON-compatible record with digests, never raw content."""
        return {
            "schema": "context-v2",
            "budget": asdict(self.budget),
            "token_counter_id": self.token_counter_id,
            "as_of": self.as_of,
            "used_chars": self.used_chars,
            "used_tokens": self.used_tokens,
            "rendered_sha256": self.rendered_sha256,
            "included": [asdict(record) for record in self.included],
            "omitted": [asdict(record) for record in self.omitted],
        }

    @property
    def manifest_json(self) -> str:
        return canonical_json(self.manifest())

    @property
    def manifest_sha256(self) -> str:
        return sha256_text(self.manifest_json)

    def render(self) -> str:
        """Render boundaries that preserve the origin's trust designation."""
        trusted = "\n".join(_render_item(item) for item in self.trusted)
        untrusted = "\n".join(_render_item(item) for item in self.untrusted)
        parts = ["<trusted-context>", trusted, "</trusted-context>"]
        if self.untrusted:
            parts.extend(["<untrusted-context>", untrusted, "</untrusted-context>"])
        return "\n".join(parts)


class ContextAssembler:
    """Select full context items under stable priority and explicit limits."""

    def __init__(
        self,
        budget: ContextBudget,
        *,
        token_counter: TokenCounter | None = None,
        token_counter_id: str = "characters-v1",
    ) -> None:
        if not isinstance(token_counter_id, str) or not token_counter_id:
            raise ValueError("token_counter_id must be a nonempty string")
        self._budget = budget
        self._token_counter = token_counter or len
        self._token_counter_id = token_counter_id

    def assemble(
        self,
        required: tuple[ContextItem, ...],
        optional: tuple[ContextItem, ...] = (),
        *,
        as_of: int | None = None,
        allow_untrusted: bool = True,
    ) -> ContextAssembly:
        """Return a full-or-omitted context window and its provenance manifest."""
        if as_of is not None and type(as_of) is not int:
            raise TypeError("context as_of must be an integer or None")
        if type(allow_untrusted) is not bool:
            raise TypeError("context allow_untrusted must be a boolean")
        self._validate_unique(required, optional)
        temporal_items = [
            item.item_id
            for item in (*required, *optional)
            if item.created_at is not None or item.expires_at is not None
        ]
        if temporal_items and as_of is None:
            raise ContextTemporalError("context with lifetime metadata needs as_of")
        future_items = [
            item.item_id
            for item in (*required, *optional)
            if as_of is not None and item.created_at is not None and item.created_at > as_of
        ]
        if future_items:
            raise ContextTemporalError("context created after as_of: " + ", ".join(future_items))
        untrusted_required = [item.item_id for item in required if item.trust == "untrusted"]
        if untrusted_required and not allow_untrusted:
            message = "required context denied by trust policy: " + ", ".join(untrusted_required)
            raise ContextTrustError(message)
        expired_required = [item.item_id for item in required if item.expired_at(as_of)]
        if expired_required:
            raise ContextExpiryError("required context expired: " + ", ".join(expired_required))

        admitted = list(required)
        omitted: list[ContextRecord] = []
        for item in optional:
            if item.expired_at(as_of):
                omitted.append(self._record(item, "expired"))
        optional_live = [item for item in optional if not item.expired_at(as_of)]
        if not self._fits(admitted):
            names = ", ".join(item.item_id for item in required)
            raise ContextBudgetError(f"required context exceeds budget: {names}")

        for item in sorted(
            optional_live,
            key=lambda value: (-value.priority, value.source, value.item_id, value.content_sha256),
        ):
            if item.trust == "untrusted" and not allow_untrusted:
                omitted.append(self._record(item, "untrusted_policy"))
                continue
            proposed = [*admitted, item]
            if self._fits(proposed):
                admitted.append(item)
            else:
                has_higher_priority = any(
                    existing.priority > item.priority
                    for existing in admitted
                    if existing not in required
                )
                reason = "lower_priority" if has_higher_priority else "budget"
                omitted.append(self._record(item, reason))

        trusted = tuple(item for item in admitted if item.trust == "trusted")
        untrusted = tuple(item for item in admitted if item.trust == "untrusted")
        rendered = self._render(trusted, untrusted)
        included = tuple(
            self._record(item, "required" if item in required else "optional_admitted")
            for item in admitted
        )
        return ContextAssembly(
            budget=self._budget,
            token_counter_id=self._token_counter_id,
            as_of=as_of,
            used_chars=len(rendered),
            used_tokens=self._count_tokens(rendered),
            trusted=trusted,
            untrusted=untrusted,
            included=included,
            omitted=tuple(sorted(omitted, key=lambda record: record.item_id)),
        )

    def _fits(self, items: list[ContextItem]) -> bool:
        trusted = tuple(item for item in items if item.trust == "trusted")
        untrusted = tuple(item for item in items if item.trust == "untrusted")
        rendered = self._render(trusted, untrusted)
        if len(rendered) > self._budget.max_chars:
            return False
        return (
            self._budget.max_tokens is None
            or self._count_tokens(rendered) <= self._budget.max_tokens
        )

    def _record(self, item: ContextItem, reason: str) -> ContextRecord:
        return ContextRecord(
            item_id=item.item_id,
            source=item.source,
            source_sha256=item.source_sha256,
            trust=item.trust,
            char_count=item.rendered_char_count,
            token_count=self._count_tokens(escape(item.content, quote=False)),
            priority=item.priority,
            created_at=item.created_at,
            expires_at=item.expires_at,
            reason=reason,
            content_sha256=item.content_sha256,
        )

    def _count_tokens(self, text: str) -> int:
        value = self._token_counter(text)
        if type(value) is not int or value < 0:
            raise ValueError("token counter must return a nonnegative integer")
        return value

    @staticmethod
    def _validate_unique(
        required: tuple[ContextItem, ...], optional: tuple[ContextItem, ...]
    ) -> None:
        ids = [item.item_id for item in (*required, *optional)]
        if len(set(ids)) != len(ids):
            raise ValueError("context item_id values must be unique")

    @staticmethod
    def _render(trusted: tuple[ContextItem, ...], untrusted: tuple[ContextItem, ...]) -> str:
        return ContextAssembly(
            budget=ContextBudget(max_chars=1),
            token_counter_id="render-only-v1",
            as_of=None,
            used_chars=0,
            used_tokens=0,
            trusted=trusted,
            untrusted=untrusted,
            included=(),
            omitted=(),
        ).render()


def _render_item(item: ContextItem) -> str:
    """Keep every source boundary visible without placing source text in manifests."""
    item_id = escape(item.item_id, quote=True)
    return (
        f'<context-item id="{item_id}" source-sha256="{item.source_sha256}">'
        f"{escape(item.content, quote=False)}</context-item>"
    )
