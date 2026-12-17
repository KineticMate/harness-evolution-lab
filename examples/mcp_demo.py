"""Call HEL's stdio MCP server through an actual MCP client.

Run from the repository root with ``.venv/bin/python -m examples.mcp_demo``.
It lists public datasets and evaluates one deterministic DEV task. No model,
network call, sealed case, release action or harness edit is involved.
"""

from __future__ import annotations

import json
import sys
from tempfile import TemporaryDirectory

import anyio
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


async def run(store: str) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "hel.cli", "mcp", "serve", "--root", "."],
        cwd=".",
        env={"HEL_ARTIFACTS": store},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
        await client.initialize()
        tools = await client.list_tools()
        catalog = await client.call_tool("list_datasets", {})
        result = await client.call_tool(
            "eval_run",
            {
                "harness": "harnesses/search-agent",
                "dataset": "search-v1",
                "split": "dev",
                "limit": 1,
            },
        )
    assert not catalog.is_error and not result.is_error
    catalog_data = catalog.structured_content
    result_data = result.structured_content
    assert isinstance(catalog_data, dict) and isinstance(result_data, dict)
    summary = result_data["summary"]
    output = {
        "mcp_tools": [tool.name for tool in tools.tools],
        "public_datasets": [row["id"] for row in catalog_data["datasets"]],
        "accessible_splits": sorted(
            {key for row in catalog_data["datasets"] for key in row["splits"]}
        ),
        "evaluation": {
            "harness": result_data["harness"]["harness_id"],
            "tasks": summary["n_tasks"],
            "success": summary["success"],
            "spend": result_data["spend"],
            "warnings": result_data["warnings"],
        },
    }
    print(json.dumps(output, indent=2, sort_keys=True))


if __name__ == "__main__":
    with TemporaryDirectory() as store:
        anyio.run(run, store)
