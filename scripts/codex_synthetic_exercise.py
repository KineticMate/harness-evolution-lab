#!/usr/bin/env python3
"""Run P25's disposable-checkout exercise without Codex, a model, or a network.

This is evidence for the isolation contract, not evidence of coding-agent
quality.  It intentionally injects a synthetic event stream rather than
starting the ``codex`` executable.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Imported after adding the repository root for direct ``python scripts/...`` use.
from hel.adapters.codex_runner import (  # noqa: E402
    CodexProfile,
    CodexRunOutput,
    plan,
    run_in_isolation,
)


def synthetic_runner(_plan: object, checkout: Path) -> CodexRunOutput:
    """A harmless stand-in that sees only the disposable checkout."""
    assert not (checkout / ".env").exists()
    return CodexRunOutput(
        events_jsonl="\n".join(
            (
                '{"type":"thread.started","thread_id":"p25-synthetic"}',
                '{"type":"item.completed","item":{"type":"command_execution"}}',
                '{"type":"turn.completed"}',
            )
        ),
        exit_code=0,
    )


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="hel-p25-source-") as temporary:
        source = Path(temporary) / "source"
        source.mkdir()
        (source / ".git").mkdir()
        (source / "task.txt").write_text("public fixture\n", encoding="utf-8")
        (source / ".env").write_text("PRIVATE=not-copied\n", encoding="utf-8")
        source_plan = plan(
            source.resolve(),
            "Inspect task.txt without changing the checkout.",
            CodexProfile(model="gpt-6.2-sol", reasoning_effort="low"),
        )
        receipt = run_in_isolation(
            source_plan,
            approved=True,
            runner=synthetic_runner,
            # This oracle is withheld from synthetic_runner.
            hidden_check=lambda copy: (
                (copy / "task.txt").read_text(encoding="utf-8") == "public fixture\n"
            ),
        )
    print(
        json.dumps(
            {
                "completed": receipt.receipt.completed,
                "hidden_check_passed": receipt.hidden_check_passed,
                "source_unchanged": receipt.source_unchanged,
                "api_spend_usd": receipt.api_spend_usd,
                "codex_started": False,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
