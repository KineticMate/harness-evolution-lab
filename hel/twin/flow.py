"""Flow graph and coverage: which paths through an agent's tools the scenarios exercise.

An adapter that supports coverage declares its flow graph: nodes are ``entry``, one
``intent:<name>`` node per intent the agent can choose, one node per tool and ``end``;
edges are the transitions the design allows. A run's path is
``entry -> intent:<chosen> -> tool calls in order -> end``.

The report counts visited nodes and edges, lists untested edges, and lists observed
transitions the graph does not allow, which point at an agent going off-design.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from hel.core.types import RunRecord, Span


@dataclass(frozen=True)
class FlowGraph:
    nodes: tuple[str, ...]
    edges: tuple[tuple[str, str], ...]


@dataclass
class CoverageReport:
    nodes_total: int
    nodes_visited: int
    edges_total: int
    edges_visited: int
    untested_edges: list[tuple[str, str]]
    unexpected_edges: list[tuple[str, str]]
    edge_counts: dict[str, int] = field(default_factory=dict)
    paths: dict[str, list[str]] = field(default_factory=dict)

    @property
    def node_coverage(self) -> float:
        return self.nodes_visited / max(1, self.nodes_total)

    @property
    def edge_coverage(self) -> float:
        return self.edges_visited / max(1, self.edges_total)

    def to_dict(self) -> dict[str, Any]:
        return {
            "nodes": f"{self.nodes_visited}/{self.nodes_total}",
            "edges": f"{self.edges_visited}/{self.edges_total}",
            "node_coverage": round(self.node_coverage, 4),
            "edge_coverage": round(self.edge_coverage, 4),
            "untested_edges": [f"{a} -> {b}" for a, b in self.untested_edges],
            "unexpected_edges": [f"{a} -> {b}" for a, b in self.unexpected_edges],
            "edge_counts": self.edge_counts,
            "paths": {k: " -> ".join(v) for k, v in self.paths.items()},
        }


def path_of(run: RunRecord, spans: list[Span]) -> list[str]:
    intent = (run.output.metadata.get("intent") if run.output else None) or "none"
    tools = [s.tool_name or "?" for s in spans if s.operation == "tool.call"]
    return ["entry", f"intent:{intent}", *tools, "end"]


def coverage(graph: FlowGraph, paths: dict[str, list[str]]) -> CoverageReport:
    allowed = set(graph.edges)
    counts: Counter[tuple[str, str]] = Counter()
    visited_nodes: set[str] = set()
    for path in paths.values():
        visited_nodes.update(path)
        counts.update(zip(path, path[1:], strict=False))
    observed = set(counts)
    return CoverageReport(
        nodes_total=len(graph.nodes),
        nodes_visited=len(visited_nodes & set(graph.nodes)),
        edges_total=len(allowed),
        edges_visited=len(observed & allowed),
        untested_edges=sorted(allowed - observed),
        unexpected_edges=sorted(observed - allowed),
        edge_counts={f"{a} -> {b}": n for (a, b), n in sorted(counts.items())},
        paths=dict(sorted(paths.items())),
    )
