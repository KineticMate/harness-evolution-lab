"""Fail-closed planning and receipt parsing for local Codex experiments.

The module deliberately does not start Codex.  A caller must separately obtain
human approval for subscription usage and run the returned command in a
disposable checkout.  Keeping planning pure makes the boundary testable without
spending quota or loading local credentials.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from hel.core.util import sha256_file, sha256_text


class CodexRunnerError(ValueError):
    """The planned invocation or its untrusted event stream is invalid."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CodexProfile(_Frozen):
    """The explicit, intentionally small configuration surface for P25."""

    model: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]{1,63}$")
    reasoning_effort: str = Field(pattern=r"^(low|medium|high|xhigh)$")


class CodexPlan(_Frozen):
    """An inert command plan for a repository-owned disposable checkout."""

    executable: str = "codex"
    workspace: Path
    prompt: str = Field(min_length=1, max_length=12_000)
    profile: CodexProfile
    command: tuple[str, ...]
    stdin: str
    prompt_sha256: str

    @model_validator(mode="after")
    def _restricted(self) -> CodexPlan:
        if self.executable != "codex" or not self.workspace.is_absolute():
            raise ValueError("only an absolute local Codex workspace is allowed")
        if (
            not self.prompt.strip()
            or "\x00" in self.prompt
            or self.prompt_sha256 != sha256_text(self.prompt)
        ):
            raise ValueError("invalid prompt or fingerprint")
        expected = _command(self.workspace, self.profile)
        if self.command != expected or self.stdin != self.prompt:
            raise ValueError("plan command and stdin must be the canonical restricted form")
        forbidden = {"--cloud", "--remote", "--worktree", "--trust", "--approve-for-me"}
        if forbidden & set(self.command):
            raise ValueError("plan contains a forbidden Codex execution option")
        return self


def _command(workspace: Path, profile: CodexProfile) -> tuple[str, ...]:
    """Return the one P25 command form accepted by this local runner."""
    return (
        "codex",
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--sandbox",
        "read-only",
        "--json",
        "--model",
        profile.model,
        "--config",
        f'model_reasoning_effort="{profile.reasoning_effort}"',
        "--cd",
        str(workspace),
        "-",
    )


def plan(workspace: Path, prompt: str, profile: CodexProfile) -> CodexPlan:
    """Build a read-only, ephemeral command without inspecting credentials."""
    resolved = workspace.resolve()
    if not workspace.is_absolute() or not resolved.is_dir() or not (resolved / ".git").exists():
        raise CodexRunnerError("workspace must be an absolute Git checkout")
    if not prompt.strip():
        raise CodexRunnerError("prompt must not be blank")
    if "\x00" in prompt:
        raise CodexRunnerError("prompt must not contain NUL")
    command = _command(resolved, profile)
    return CodexPlan(
        workspace=resolved,
        prompt=prompt,
        profile=profile,
        command=command,
        stdin=prompt,
        prompt_sha256=sha256_text(prompt),
    )


@dataclass(frozen=True)
class CodexReceipt:
    """Safe aggregate of a ``codex exec --json`` event stream."""

    thread_id: str | None
    event_types: tuple[str, ...]
    command_items: int
    completed: bool
    terminal_error: bool
    raw_sha256: str
    usage: CodexUsage | None = None


@dataclass(frozen=True)
class CodexUsage:
    """Provider-reported token counts, if a JSONL terminal event supplies them.

    These are usage units, not an API invoice.  Codex subscription quota must
    never be converted into a dollar amount by this module.
    """

    input_tokens: int
    output_tokens: int
    cached_input_tokens: int = 0


@dataclass(frozen=True)
class CodexRunOutput:
    """Result supplied by an injected local process adapter.

    P25 deliberately does not include a subprocess adapter for ``codex``.  It
    keeps the approval and disposable-checkout boundary testable without
    loading credentials or starting a subscription-backed session.
    """

    events_jsonl: str
    exit_code: int
    timed_out: bool = False


@dataclass(frozen=True)
class CodexExecutionReceipt:
    """Sanitized evidence from one explicitly approved disposable trial."""

    receipt: CodexReceipt
    exit_code: int
    timed_out: bool
    source_unchanged: bool
    hidden_check_passed: bool
    billing_kind: Literal["subscription_quota"] = "subscription_quota"
    api_spend_usd: None = None


def parse_receipt(events_jsonl: str) -> CodexReceipt:
    """Parse an event stream without retaining model text, prompts, or tool output."""
    if not events_jsonl.strip():
        raise CodexRunnerError("Codex event stream is empty")
    types: list[str] = []
    thread_id: str | None = None
    commands = 0
    completed = False
    terminal_error = False
    usage: CodexUsage | None = None
    for line in events_jsonl.splitlines():
        if not line.strip():
            continue
        try:
            event: Any = json.loads(line)
        except json.JSONDecodeError as exc:
            raise CodexRunnerError("Codex event stream contains invalid JSON") from exc
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            raise CodexRunnerError("Codex event must be an object with a type")
        kind = event["type"]
        types.append(kind)
        if kind == "thread.started":
            candidate = event.get("thread_id")
            if not isinstance(candidate, str) or not candidate:
                raise CodexRunnerError("thread.started needs a nonempty thread_id")
            if thread_id is not None and thread_id != candidate:
                raise CodexRunnerError("event stream names more than one thread")
            thread_id = candidate
        if (
            kind == "item.completed"
            and isinstance(event.get("item"), dict)
            and event["item"].get("type") == "command_execution"
        ):
            commands += 1
        if kind == "turn.completed":
            if completed:
                raise CodexRunnerError("event stream has more than one completed turn")
            completed = True
            if "usage" in event:
                candidate_usage = event["usage"]
                if not isinstance(candidate_usage, dict):
                    raise CodexRunnerError("turn.completed usage must be an object")
                values = {
                    name: candidate_usage.get(name, 0)
                    for name in ("input_tokens", "output_tokens", "cached_input_tokens")
                }
                if not all(isinstance(value, int) and value >= 0 for value in values.values()):
                    raise CodexRunnerError("turn.completed usage must contain nonnegative integers")
                usage = CodexUsage(**values)
        if kind in {"error", "turn.failed"}:
            terminal_error = True
    if thread_id is None:
        raise CodexRunnerError("event stream lacks thread.started")
    return CodexReceipt(
        thread_id=thread_id,
        event_types=tuple(types),
        command_items=commands,
        completed=completed,
        terminal_error=terminal_error,
        raw_sha256=sha256_text(events_jsonl),
        usage=usage,
    )


_COPY_EXCLUDED = {".git", ".codex", "node_modules", "dist", "build", "coverage", ".env"}


def _ignored_copy_names(_directory: str, names: list[str]) -> set[str]:
    """Keep credentials, Codex state and generated bulk out of a trial copy."""
    return {
        name
        for name in names
        if name in _COPY_EXCLUDED or name.startswith(".env.") or name == "__pycache__"
    }


def _tree_digest(root: Path) -> str:
    """Fingerprint public source without following links or reading dotenv files."""
    rows: list[str] = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part in _COPY_EXCLUDED or part.startswith(".env.") for part in relative.parts):
            continue
        if path.is_symlink():
            raise CodexRunnerError("symlinks are not allowed in an isolated Codex trial")
        if path.is_file():
            rows.append(f"{relative.as_posix()}:{sha256_file(path)}")
    return sha256_text("\n".join(rows))


def run_in_isolation(
    source_plan: CodexPlan,
    *,
    approved: bool,
    runner: Callable[[CodexPlan, Path], CodexRunOutput],
    hidden_check: Callable[[Path], bool],
) -> CodexExecutionReceipt:
    """Exercise an injected runner in a disposable copy after explicit consent.

    ``runner`` receives only the copy and its re-planned, read-only command.
    ``hidden_check`` is invoked only after it returns, so its oracle is not
    passed to the runner.  This function cannot launch Codex itself; a future
    live adapter needs a distinct, reviewed approval boundary.
    """
    if not approved:
        raise CodexRunnerError("explicit approval is required before subscription usage")
    original_digest = _tree_digest(source_plan.workspace)
    with tempfile.TemporaryDirectory(prefix="hel-codex-trial-") as temporary:
        copied = Path(temporary) / "checkout"
        shutil.copytree(source_plan.workspace, copied, ignore=_ignored_copy_names)
        # ``plan`` intentionally accepts only a Git checkout.  The copy has no
        # history, but an empty marker is sufficient for the offline boundary.
        (copied / ".git").mkdir()
        isolated_plan = plan(copied.resolve(), source_plan.prompt, source_plan.profile)
        output = runner(isolated_plan, copied)
        receipt = parse_receipt(output.events_jsonl)
        hidden_check_passed = bool(hidden_check(copied))
        source_unchanged = _tree_digest(source_plan.workspace) == original_digest
    return CodexExecutionReceipt(
        receipt=receipt,
        exit_code=output.exit_code,
        timed_out=output.timed_out,
        source_unchanged=source_unchanged,
        hidden_check_passed=hidden_check_passed,
    )
