"""MCP server: drive the measure, replay, diagnose and compare loop from a coding agent.

``service`` holds the tool logic and imports nothing from the MCP SDK, so it is typed
and tested like the rest of HEL. ``server`` registers those functions as MCP tools and
needs the optional extra (``pip install -e '.[mcp]'``).
"""
