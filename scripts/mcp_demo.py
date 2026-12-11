"""Drive hel-mcp over stdio the way a coding agent would, and print a short transcript.

This is the session behind assets/demo.gif. It starts the server on a lab root (an empty
directory gets the example lab), evaluates and diagnoses a pinned baseline, evolves it,
and then shows two calls the server refuses. Deterministic adapters only: no API key,
no spend.

    .venv/bin/python scripts/mcp_demo.py --root /tmp/hel-lab

``--server`` starts hel-mcp another way, for example through uvx as Claude Code does:
``--server "uvx --from 'harness-evolution-lab[mcp,llm] @ git+<repository URL>' hel-mcp"``.
"""

from __future__ import annotations

import argparse
import shlex
import sys
from typing import Any

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

BASELINE = "baselines/orders-agent-v0.1.0"
DATASET = "orders-v1"


def say(line: str = "") -> None:
    print(line, flush=True)


def tool(name: str, args: dict[str, Any]) -> None:
    shown = ", ".join(f"{k}={v!r}" for k, v in args.items())
    say(f"> {name}({shown})")


async def session(command: list[str]) -> None:
    params = StdioServerParameters(command=command[0], args=command[1:])
    async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
            tool(name, args)
            result = await client.call_tool(name, args)
            if result.is_error:
                return True, " ".join(getattr(c, "text", "") for c in result.content)
            return False, result.structured_content

        _, listed = await call("list_harnesses", {})
        paths = [row["path"] for row in listed["harnesses"]]
        baselines = [p for p in paths if p.startswith("baselines/")]
        say(f"  {len(paths)} harnesses, {len(baselines)} of them pinned v0.1.0 baselines")

        _, run = await call("eval_run", {"harness": BASELINE, "dataset": DATASET})
        summary = run["summary"]
        failed = summary["n_tasks"] - round(summary["success"] * summary["n_tasks"])
        total = summary["n_tasks"]
        say(f"  DEV success {summary['success']:.3f}, {failed} of {total} tasks failed")

        _, diag = await call("diagnose", {"harness": BASELINE, "dataset": DATASET})
        for cluster in diag["clusters"][:3]:
            files = ", ".join(cluster["linked_artifacts"]) or "-"
            pattern = cluster["observed_pattern"].split("(")[0]
            say(f"  {cluster['severity']:<8} x{cluster['count']:<3} {pattern:<44} -> {files}")

        _, evo = await call("evolve", {"harness": BASELINE, "dataset": DATASET, "rounds": 4})
        for i, rnd in enumerate(evo["rounds"], 1):
            verdicts = rnd["verdicts"]
            best = max(
                (v["selection_delta_pp"] for v in verdicts if v["eligible"]),
                default=None,
            )
            rejected = sum(1 for v in verdicts if not v["eligible"])
            gain = f"{best:+.2f} pp on SELECTION" if best is not None else "no eligible candidate"
            say(f"  round {i}: {rnd['decision']:<9} {gain}, {rejected} of {len(verdicts)} rejected")
        say(f"  final harness {evo['final_sha'][:12]}; sealed holdout and approval stay human")

        is_error, text = await call(
            "eval_run", {"harness": "harnesses/orders-llm-agent", "dataset": "orders-v2"}
        )
        assert is_error
        say("  refused: " + text.split("refused: ", 1)[-1].split(";")[0])

        is_error, text = await call(
            "eval_run", {"harness": BASELINE, "dataset": DATASET, "split": "sealed"}
        )
        assert is_error
        say("  refused: the sealed split is not reachable from the server")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", required=True, help="lab root; an empty one is seeded")
    parser.add_argument("--server", default=None, help="command that starts hel-mcp")
    args = parser.parse_args()
    server = shlex.split(args.server) if args.server else [sys.executable, "-m", "hel.mcp.server"]
    anyio.run(session, [*server, "--root", args.root])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
