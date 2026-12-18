"""Exercise the installed ``hel-mcp`` entry point over real stdio.

Run this after installing a wheel with its ``mcp`` extra.  The script deliberately
starts from an empty directory, so it cannot use a checkout as its lab or import
HEL from the source tree.  It only calls read-only MCP tools and makes no provider
request.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

EXPECTED_TOOLS = {
    "compare",
    "diagnose",
    "eval_run",
    "evolve",
    "list_datasets",
    "list_harnesses",
    "registry_log",
    "replay_event",
    "replay_fork",
    "show_run",
}


def installed_command(name: str) -> Path:
    # Keep the venv path. Resolving Python follows its symlink to the base interpreter
    # and would then look for the console script outside the installed environment.
    command = Path(sys.executable).parent / name
    if not command.is_file():
        raise FileNotFoundError(f"Installed console script is missing: {command}")
    return command


async def verify(root: Path) -> None:
    artifacts = root.parent / "artifacts"
    command = installed_command("hel-mcp")
    params = StdioServerParameters(
        command=str(command),
        args=["--root", str(root)],
        cwd=str(root.parent),
        env={"HEL_ARTIFACTS": str(artifacts), "PYTHONDONTWRITEBYTECODE": "1"},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
        await client.initialize()
        tools = await client.list_tools()
        result = await client.call_tool("list_datasets", {})

    names = {tool.name for tool in tools.tools}
    if names != EXPECTED_TOOLS:
        raise RuntimeError(f"Unexpected MCP tool surface: {sorted(names)}")
    if result.is_error or not isinstance(result.structured_content, dict):
        raise RuntimeError("Installed MCP server did not return a dataset catalog")
    datasets = result.structured_content["datasets"]
    if not any(row["id"] == "search-v1" for row in datasets):
        raise RuntimeError("Seeded MCP lab has no public search-v1 dataset")
    if not (root / "harnesses").is_dir() or not (root / "datasets").is_dir():
        raise RuntimeError("MCP server did not seed its example lab")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="hel-mcp-installed-") as temporary:
        root = Path(temporary) / "lab"
        asyncio.run(verify(root))
    print("Installed MCP stdio server: OK")
