import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from hel.adapters.codex_runner import (
    CodexPlan,
    CodexProfile,
    CodexRunnerError,
    CodexRunOutput,
    parse_receipt,
    plan,
    run_in_isolation,
)


def checkout(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    root.mkdir()
    (root / ".git").mkdir()
    return root


def test_plan_is_ephemeral_read_only_and_explicit(tmp_path: Path) -> None:
    profile = CodexProfile(model="gpt-6.2-sol", reasoning_effort="medium")
    result = plan(checkout(tmp_path), "Inspect this checkout only.", profile)
    assert result.command[:7] == (
        "codex",
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--sandbox",
        "read-only",
        "--json",
    )
    assert "--cloud" not in result.command
    assert "--model" in result.command
    assert result.command[-1] == "-"
    assert result.stdin == result.prompt
    assert "--ignore-rules" not in result.command


def test_plan_cannot_be_deserialized_with_a_less_restricted_command(tmp_path: Path) -> None:
    profile = CodexProfile(model="gpt-6.2-sol", reasoning_effort="medium")
    result = plan(checkout(tmp_path), "--this is prompt text, never an argument", profile)
    data = result.model_dump()
    data["command"] = tuple(part for part in result.command if part != "--ephemeral")
    with pytest.raises(ValidationError, match="canonical"):
        type(result).model_validate(data)


def test_plan_rejects_non_checkout_and_blank_prompt(tmp_path: Path) -> None:
    with pytest.raises(CodexRunnerError, match="Git checkout"):
        plan(tmp_path, "read", CodexProfile(model="gpt-6.2-sol", reasoning_effort="low"))
    with pytest.raises(CodexRunnerError, match="blank"):
        plan(checkout(tmp_path), "   ", CodexProfile(model="gpt-6.2-sol", reasoning_effort="low"))


def test_profile_is_bounded() -> None:
    with pytest.raises(ValidationError):
        CodexProfile(model="gpt-6.2-sol", reasoning_effort="ultra")


def test_parser_retains_only_safe_aggregate() -> None:
    events = "\n".join(
        json.dumps(row)
        for row in [
            {"type": "thread.started", "thread_id": "thread-1"},
            {
                "type": "item.completed",
                "item": {"type": "command_execution", "command": "cat .env"},
            },
            {
                "type": "turn.completed",
                "response": "private model prose",
                "usage": {"input_tokens": 9, "output_tokens": 4, "cached_input_tokens": 2},
            },
        ]
    )
    receipt = parse_receipt(events)
    assert receipt.thread_id == "thread-1"
    assert receipt.command_items == 1
    assert receipt.completed is True
    assert receipt.terminal_error is False
    assert receipt.usage is not None
    assert receipt.usage.input_tokens == 9
    assert "private model prose" not in repr(receipt)


@pytest.mark.parametrize("events", ["", "not json", '{"type": 2}', '{"type":"thread.started"}'])
def test_parser_rejects_invalid_streams(events: str) -> None:
    with pytest.raises(CodexRunnerError):
        parse_receipt(events)


def test_parser_rejects_multiple_threads_or_completed_turns() -> None:
    with pytest.raises(CodexRunnerError, match="more than one thread"):
        parse_receipt(
            '{"type":"thread.started","thread_id":"a"}\n{"type":"thread.started","thread_id":"b"}'
        )
    with pytest.raises(CodexRunnerError, match="more than one completed"):
        parse_receipt(
            '{"type":"thread.started","thread_id":"a"}\n{"type":"turn.completed"}\n{"type":"turn.completed"}'
        )


def test_parser_rejects_malformed_usage() -> None:
    with pytest.raises(CodexRunnerError, match="usage"):
        parse_receipt(
            '{"type":"thread.started","thread_id":"a"}\n'
            '{"type":"turn.completed","usage":{"input_tokens":-1}}'
        )


def test_isolated_trial_requires_explicit_approval(tmp_path: Path) -> None:
    source = checkout(tmp_path)
    source_plan = plan(
        source, "Inspect only.", CodexProfile(model="gpt-6.2-sol", reasoning_effort="low")
    )
    with pytest.raises(CodexRunnerError, match="explicit approval"):
        run_in_isolation(
            source_plan,
            approved=False,
            runner=lambda _plan, _copy: pytest.fail("runner must not be called"),
            hidden_check=lambda _copy: pytest.fail("checker must not be called"),
        )


def test_isolated_trial_hides_dotenv_and_preserves_source(tmp_path: Path) -> None:
    source = checkout(tmp_path)
    (source / "public.txt").write_text("frozen input\n", encoding="utf-8")
    (source / ".env").write_text("API_KEY=not-for-trial\n", encoding="utf-8")
    source_plan = plan(
        source,
        "Inspect the public input only.",
        CodexProfile(model="gpt-6.2-sol", reasoning_effort="low"),
    )
    observed: dict[str, object] = {}

    def synthetic_runner(isolated_plan: CodexPlan, copied: Path) -> CodexRunOutput:
        observed["workspace"] = isolated_plan.workspace
        observed["dotenv_present"] = (copied / ".env").exists()
        observed["read_only"] = "read-only" in isolated_plan.command
        return CodexRunOutput(
            events_jsonl=(
                '{"type":"thread.started","thread_id":"synthetic-1"}\n'
                '{"type":"item.completed","item":{"type":"command_execution"}}\n'
                '{"type":"turn.completed"}'
            ),
            exit_code=0,
        )

    def hidden_check(copied: Path) -> bool:
        # This assertion is deliberately outside synthetic_runner's inputs.
        return (copied / "public.txt").read_text(encoding="utf-8") == "frozen input\n"

    receipt = run_in_isolation(
        source_plan, approved=True, runner=synthetic_runner, hidden_check=hidden_check
    )
    assert observed["workspace"] != source.resolve()
    assert observed["dotenv_present"] is False
    assert observed["read_only"] is True
    assert receipt.hidden_check_passed is True
    assert receipt.source_unchanged is True
    assert receipt.billing_kind == "subscription_quota"
    assert receipt.api_spend_usd is None


def test_isolated_trial_records_timeout_without_pricing_it(tmp_path: Path) -> None:
    source_plan = plan(
        checkout(tmp_path),
        "Inspect only.",
        CodexProfile(model="gpt-6.2-sol", reasoning_effort="low"),
    )
    receipt = run_in_isolation(
        source_plan,
        approved=True,
        runner=lambda _plan, _copy: CodexRunOutput(
            events_jsonl='{"type":"thread.started","thread_id":"timeout-1"}',
            exit_code=124,
            timed_out=True,
        ),
        hidden_check=lambda _copy: True,
    )
    assert receipt.timed_out is True
    assert receipt.receipt.completed is False
    assert receipt.api_spend_usd is None
