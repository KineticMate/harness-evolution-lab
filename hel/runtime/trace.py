"""Integrity-checked offline runtime traces. No executable callbacks are loaded from disk."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from hel.core.types import CassetteEntry, Model, Task, TaskInput
from hel.core.util import canonical_json, sha256_file, sha256_text
from hel.observability.recorder import redact
from hel.runtime.context import ContextAssembly


def dev_input(task: Task) -> TaskInput:
    """Only public task input crosses the offline development boundary."""
    if task.split != "dev":
        raise ValueError("development runtime requires DEV")
    return task.to_input()


def digest(value: object) -> str:
    return sha256_text(canonical_json(value))


class Compatibility(Model):
    runtime: str
    tools: str
    fixture: str
    inputs: str

    @classmethod
    def current(cls, *, tools: object, fixture: object, inputs: object) -> Compatibility:
        return cls(
            runtime=digest(
                [
                    sha256_file(Path(__file__).with_name(name))
                    for name in ("loop.py", "context.py", "trace.py")
                ]
            ),
            tools=digest(tools),
            fixture=digest(fixture),
            inputs=digest(inputs),
        )


class Window(Model):
    manifest: dict[str, Any]
    sha256: str
    chars: int = Field(ge=0)
    trust_counts: dict[str, int]

    @classmethod
    def capture(cls, window: ContextAssembly) -> Window:
        return cls(
            manifest=window.manifest(),
            sha256=window.manifest_sha256,
            chars=window.used_chars,
            trust_counts=dict(Counter(item.trust for item in window.included)),
        )

    @model_validator(mode="after")
    def check_manifest(self) -> Window:
        if digest(self.manifest) != self.sha256:
            raise ValueError("context manifest mismatch")
        return self


class Trace(Model):
    schema_version: Literal["hel-runtime-v1"] = "hel-runtime-v1"
    compatibility: Compatibility
    scenario: dict[str, Any]
    result: dict[str, Any]
    windows: list[Window]
    cassette: list[CassetteEntry]
    checkpoints: list[dict[str, Any]]
    context_digest: str
    inspection_only: bool = False

    @model_validator(mode="after")
    def check(self) -> Trace:
        if self.context_digest != digest([w.sha256 for w in self.windows]):
            raise ValueError("context sequence mismatch")
        if len(self.cassette) != len(self.checkpoints):
            raise ValueError("missing state checkpoint")
        return self


SENSITIVE = frozenset({"authorization", "password", "secret", "token", "api_key"})


def scrub(value: Any, keys: frozenset[str]) -> Any:
    if isinstance(value, dict):
        return {
            k: "[REDACTED]" if k.casefold() in keys else scrub(v, keys) for k, v in value.items()
        }
    if isinstance(value, list):
        return [scrub(v, keys) for v in value]
    return redact(value)


def save_trace(path: Path, trace: Trace, *, sensitive: Iterable[str] = ()) -> str:
    """Create once. A redacted recording can only be inspected."""
    raw = trace.model_dump(mode="json")
    payload = scrub(raw, SENSITIVE.union(k.casefold() for k in sensitive))
    if payload != raw:
        payload["inspection_only"] = True
    checksum = digest(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as target:
        target.write(canonical_json({"sha256": checksum, "payload": payload}) + "\n")
    return checksum


def inspect_trace(path: Path) -> dict[str, Any]:
    """Accept legacy empty recordings for inspection only."""
    data = json.loads(path.read_text().strip() or "null")
    if data in (None, {}, []):
        return {"status": "empty", "inspection_only": True}
    if (
        not isinstance(data, dict)
        or set(data) != {"sha256", "payload"}
        or not isinstance(data["payload"], dict)
        or digest(data["payload"]) != data["sha256"]
    ):
        raise ValueError("trace checksum mismatch")
    payload: dict[str, Any] = data["payload"]
    if payload.get("schema_version") != "hel-runtime-v1":
        raise ValueError("unsupported trace version")
    return payload


def replay_trace(
    path: Path,
    expected: Compatibility,
    *,
    allowed_sources: frozenset[str],
    reproduce: Callable[[Trace], Trace],
) -> Trace:
    """Rebuild from trusted local inputs and retained tool fixtures, then compare every field."""
    payload = inspect_trace(path)
    if payload.get("inspection_only") is not False:
        raise ValueError("trace is inspection only")
    trace = Trace.model_validate(payload)
    if trace.compatibility != expected:
        raise ValueError("incompatible runtime, tool schema, fixture or inputs")
    for window in trace.windows:
        for record in window.manifest["included"]:
            if record["source"] not in allowed_sources:
                raise ValueError("source retention policy denies replay")
    actual = reproduce(trace)
    if canonical_json(actual.model_dump(mode="json")) != canonical_json(payload):
        raise ValueError("replay diverged from recorded context, actions or findings")
    return actual
