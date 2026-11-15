"""Trace recorder: a span tree with redacted payloads, persisted as JSONL.

Only observable decisions, tool calls and their results are recorded. Durations are
taken from the simulated latency reported by tools so traces are reproducible.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from hel.core.types import Span

_SECRET_PATTERNS = [
    (re.compile(r"(?i)\b(sk|pk|ghp|gho|xox[abp])[-_][A-Za-z0-9_\-]{8,}"), "[REDACTED_TOKEN]"),
    (re.compile(r"(?i)\b(api[_-]?key|password|secret|token)\s*[=:]\s*\S+"), r"\1=[REDACTED]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[REDACTED_EMAIL]"),
]

REDACTION_POLICY_VERSION = "redact-v1"


def redact(value: Any) -> Any:
    if isinstance(value, str):
        for pattern, repl in _SECRET_PATTERNS:
            value = pattern.sub(repl, value)
        return value
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    return value


class _OpenSpan:
    def __init__(self, span_id: str, parent: str | None, seq: int, operation: str, data: Any):
        self.span_id = span_id
        self.parent = parent
        self.seq = seq
        self.operation = operation
        self.input = data
        self.output: Any = None
        self.tool_name: str | None = None
        self.duration_ms = 0.0
        self.cost_units = 0.0
        self.error_type: str | None = None


class TraceRecorder:
    def __init__(self, *, trace_id: str, run_id: str, task_id: str, harness_sha: str):
        self.trace_id = trace_id
        self.run_id = run_id
        self.task_id = task_id
        self.harness_sha = harness_sha
        self.spans: list[Span] = []
        self._stack: list[_OpenSpan] = []
        self._seq = 0

    @contextmanager
    def span(self, operation: str, input: Any = None) -> Iterator[_OpenSpan]:  # noqa: A002
        self._seq += 1
        parent = self._stack[-1].span_id if self._stack else None
        open_span = _OpenSpan(f"sp_{self._seq:03d}", parent, self._seq, operation, input)
        self._stack.append(open_span)
        try:
            yield open_span
        except Exception as exc:
            open_span.error_type = open_span.error_type or type(exc).__name__
            raise
        finally:
            self._stack.pop()
            if self._stack:  # roll simulated time and cost up the tree
                self._stack[-1].duration_ms += open_span.duration_ms
                self._stack[-1].cost_units += open_span.cost_units
            self.spans.append(
                Span(
                    trace_id=self.trace_id,
                    span_id=open_span.span_id,
                    parent_span_id=open_span.parent,
                    seq=open_span.seq,
                    run_id=self.run_id,
                    task_id=self.task_id,
                    harness_sha=self.harness_sha,
                    operation=open_span.operation,
                    tool_name=open_span.tool_name,
                    input=redact(open_span.input),
                    output=redact(open_span.output),
                    duration_ms=round(open_span.duration_ms, 3),
                    cost_units=round(open_span.cost_units, 6),
                    error_type=open_span.error_type,
                )
            )

    def ordered(self) -> list[Span]:
        return sorted(self.spans, key=lambda s: s.seq)
