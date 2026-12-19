"""Stdio MCP server over the HEL services (``hel mcp serve`` or ``hel-mcp``).

Each tool is a thin wrapper around ``hel.mcp.service``: it declares the arguments a
client sees and turns the lab's own errors into tool errors the agent can read. The
lab root is ``HEL_ROOT`` (default: the working directory), as for the CLI.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Annotated, Any, Literal, ParamSpec

import yaml
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field

from hel.control.policy import Objective
from hel.core.harness import HarnessError
from hel.core.lab import LAB_DIRS, is_lab, seed_lab
from hel.core.util import repo_root
from hel.evaluation.datasets import TRUSTED_ENV, DatasetError, SealedAccessDenied
from hel.mcp import service
from hel.replay.engine import ReplayError

INSTRUCTIONS = """\
Harness Evolution Lab: measure an agent harness, replay its failures, diagnose them and
compare a changed harness against a baseline on identical tasks.

Typical loop: list_harnesses and list_datasets; eval_run on DEV; show_run on a failed
run; replay_event to check that the trace replays; diagnose to get failure clusters and
the harness files linked to them; edit a mutable harness file in a copy; compare the
copy against the baseline on SELECTION; evolve for a deterministic adapter.

Rules: only DEV and SELECTION are reachable. The sealed holdout, release approval,
promotion and rollback are human steps on the CLI. Model-backed adapters (search-llm,
orders-llm, tau-retail-sdk) run live only when the call passes max_usd. tau-retail-sdk
runs cannot be replayed from the cassette; use replay_fork. Never weaken
control/release_gate.yaml, scorers or split isolation to make a candidate pass;
NO_CHANGE is a valid result.
"""

HARNESS = Annotated[
    str,
    Field(description="Harness directory relative to the lab root, or a snapshot SHA prefix"),
]
DATASET = Annotated[str, Field(description="Dataset id from list_datasets, e.g. search-v1")]
SPLIT = Annotated[Literal["dev", "selection"], Field(description="Public split to run")]
RUN_ID = Annotated[str, Field(description="Run id, e.g. run_0123456789ab")]
MAX_USD = Annotated[
    float | None,
    Field(
        description="USD cap for live model calls. Required for model-backed adapters "
        "(search-llm, orders-llm, tau-retail-sdk); ignored for deterministic ones"
    ),
]
LIMIT = Annotated[int | None, Field(description="Run only the first N tasks", ge=1)]

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
# Run tools write run artifacts and registry events, never harness files or gates.
RUNS = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)

P = ParamSpec("P")
LAB_ERRORS = (
    service.ToolRefused,
    SealedAccessDenied,
    HarnessError,
    DatasetError,
    ReplayError,
    FileNotFoundError,
    KeyError,
    ValueError,
    yaml.YAMLError,
)


def _tool_errors(fn: Callable[P, dict[str, Any]]) -> Callable[P, dict[str, Any]]:
    @wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> dict[str, Any]:
        try:
            return fn(*args, **kwargs)
        except service.ToolRefused as exc:
            raise ToolError(f"refused: {exc}") from exc
        except FileNotFoundError as exc:
            raise ToolError(f"not found: {exc.filename or exc}") from exc
        except LAB_ERRORS as exc:
            raise ToolError(f"{type(exc).__name__}: {exc}") from exc

    return wrapper


def build_server() -> MCPServer:
    server: MCPServer = MCPServer(name="hel", instructions=INSTRUCTIONS)

    @server.tool(annotations=READ_ONLY)
    @_tool_errors
    def list_harnesses() -> dict[str, Any]:
        """List harness directories under harnesses/: adapter, SHA, mutable files and
        static validation errors."""
        return service.list_harnesses()

    @server.tool(annotations=READ_ONLY)
    @_tool_errors
    def list_datasets() -> dict[str, Any]:
        """List datasets with their DEV and SELECTION task counts."""
        return service.list_datasets()

    @server.tool(annotations=RUNS)
    @_tool_errors
    def eval_run(
        harness: HARNESS,
        dataset: DATASET,
        split: SPLIT = "dev",
        limit: LIMIT = None,
        max_usd: MAX_USD = None,
    ) -> dict[str, Any]:
        """Run a harness on a DEV or SELECTION split and score it. Returns aggregate
        metrics and the failed runs (ids for show_run and the replay tools). Recorded runs
        are cached by harness SHA and task."""
        return service.eval_run(harness, dataset, split, limit, max_usd)

    @server.tool(annotations=READ_ONLY)
    @_tool_errors
    def show_run(run_id: RUN_ID) -> dict[str, Any]:
        """Show one recorded run: status, output, score against its task, a summary of
        its spans (operations, tool sequence, errors) and its world writes."""
        return service.show_run(run_id)

    @server.tool(annotations=RUNS)
    @_tool_errors
    def replay_event(run_id: RUN_ID) -> dict[str, Any]:
        """Re-execute a recorded run against its tool cassette, with no live tool or model
        call, and check that output and trace match the recording."""
        return service.replay_event(run_id)

    @server.tool(annotations=RUNS)
    @_tool_errors
    def replay_fork(
        run_id: RUN_ID,
        at: Annotated[int, Field(description="Recorded tool calls to replay first", ge=0)],
        harness: Annotated[
            str | None, Field(description="Harness to resume with; default: the run's own")
        ] = None,
        max_usd: MAX_USD = None,
    ) -> dict[str, Any]:
        """Resume a stateful run after `at` tool calls: the prefix is served from the
        cassette, the simulated world is restored to its checkpoint and the rest runs live
        under the given harness. Use it to test a fix on the exact state of a failure."""
        return service.replay_fork(run_id, at, harness, max_usd)

    @server.tool(annotations=RUNS)
    @_tool_errors
    def diagnose(
        harness: HARNESS, dataset: DATASET, limit: LIMIT = None, max_usd: MAX_USD = None
    ) -> dict[str, Any]:
        """Run the harness on DEV, classify failed runs and cluster them. Each cluster has
        a severity, example traces and the harness files most likely responsible."""
        return service.diagnose(harness, dataset, limit, max_usd)

    @server.tool(annotations=RUNS)
    @_tool_errors
    def compare(
        baseline: HARNESS,
        candidate: HARNESS,
        dataset: DATASET,
        split: SPLIT = "selection",
        max_usd: MAX_USD = None,
        objective: Objective | None = None,
    ) -> dict[str, Any]:
        """Paired comparison of two harnesses on identical tasks: success delta with a
        family-clustered 95% CI, cost and latency multipliers, regressions and the
        selection gate's decision. It never runs the sealed holdout."""
        return service.compare(baseline, candidate, dataset, split, max_usd, objective)

    @server.tool(annotations=RUNS)
    @_tool_errors
    def evolve(
        harness: HARNESS,
        dataset: DATASET,
        rounds: Annotated[int, Field(ge=1, le=4)] = 2,
        candidates: Annotated[int, Field(ge=1, le=8)] = 5,
        patience: Annotated[int, Field(ge=1, le=4)] = 2,
        objective: Objective | None = None,
    ) -> dict[str, Any]:
        """Diagnose, propose, test and select harness changes for a deterministic adapter
        with its heuristic proposer. The result names a candidate SHA or NO_CHANGE; the
        harness directory is never modified, and release stays a human step."""
        return service.evolve(harness, dataset, rounds, candidates, patience, objective)

    @server.tool(annotations=READ_ONLY)
    @_tool_errors
    def registry_log(
        harness_sha: Annotated[str | None, Field(description="Filter by SHA prefix")] = None,
        limit: Annotated[int, Field(ge=1, le=500)] = 50,
    ) -> dict[str, Any]:
        """Read the append-only audit log of harness status transitions, newest last."""
        return service.registry_log(harness_sha, limit)

    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hel-mcp", description="HEL MCP server (stdio)")
    parser.add_argument(
        "--root",
        default=None,
        help="lab root (default: HEL_ROOT or cwd); a missing or empty directory gets the "
        "example lab",
    )
    args = parser.parse_args(argv)
    if args.root:
        os.environ["HEL_ROOT"] = str(Path(args.root).resolve())
    root = repo_root()
    # Stdout carries the protocol; notes for the person who started the server go to stderr.
    if seed_lab(root):
        print(f"hel-mcp: copied the example lab into {root}", file=sys.stderr)
    elif not is_lab(root):
        print(
            f"hel-mcp: {root} is not a lab (no {', '.join(LAB_DIRS)}); "
            "pass --root with an empty directory to start from the example lab",
            file=sys.stderr,
        )
    # This process must never be able to read the sealed split, whatever started it.
    os.environ.pop(TRUSTED_ENV, None)
    build_server().run("stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
