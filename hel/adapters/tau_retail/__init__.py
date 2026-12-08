"""Retail customer service from tau-bench, run by a Claude Agent SDK agent.

``data/`` holds the retail domain of tau-bench (Sierra, MIT license, see
``data/LICENSE`` and ``data/SOURCE.md``): users, orders, products, the task files
converted to JSON and the tool descriptions. ``domain`` re-implements the tools over a
per-task simulated world, ``dataset`` builds ``tau-retail-v1`` from the tasks, and
``agent`` is the adapter that runs the Agent SDK.
"""
