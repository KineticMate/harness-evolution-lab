"""Private deterministic WANDS evaluator. Only task ID and raw query reach SearchAdapter."""

import json
from functools import cached_property, lru_cache

from hel.adapters.search.agent import SearchAdapter
from hel.core.harness import Harness
from hel.core.types import RunRecord, ScoredRun, TaskInput
from hel.core.util import canonical_json
from hel.evaluation.scorers import score_run
from hel.evolution.search_diagnosis import SearchObservation
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import Tool, ToolGateway
from scripts.run_p14b import digest
from scripts.wands_fixture import ARTIFACTS


class FrozenHarness(Harness):
    """Read-only in this evaluator. Skip reparsing the same policy for each query."""

    def yaml(self, rel):
        return self.parsed[rel]

    @cached_property
    def parsed(self):
        return {p: Harness.yaml(self, p) for p in self.manifest.allowed_mutations}


class World:
    def __init__(self):
        self.adapter = SearchAdapter()
        self.fixture = self.adapter.fixture_sha(ARTIFACTS)
        tool = self.adapter.tools(ARTIFACTS)["catalog_search"]

        @lru_cache(maxsize=4096)
        def search(key):
            return tool.fn(json.loads(key))

        self.search = search
        self.tools = {tool.name: Tool(tool.name, lambda args: search(canonical_json(args)))}
        self.runs = {}
        self.policies = {}
        self.calls = 0

    def execute(self, h, task):
        if task.split != "dev":
            raise ValueError("DEV only")
        key = (h.sha, digest(task.model_dump(mode="json")))
        if key not in self.runs:
            if h.sha not in self.policies:
                if errors := self.adapter.validate(h):
                    raise ValueError(errors)
                self.policies[h.sha] = FrozenHarness(h.root, h.manifest, h.files, h.sha)
            trace_id = f"wands-{h.sha[:12]}-{key[1][:16]}"
            rec = TraceRecorder(
                trace_id=trace_id, run_id=trace_id, task_id=task.id, harness_sha=h.sha
            )
            gw = ToolGateway(tools=self.tools, recorder=rec, budgets=h.manifest.budgets)
            output = self.adapter.run(
                TaskInput(task_id=task.id, query=task.query), self.policies[h.sha], gw, rec
            )
            run = RunRecord(
                run_id=trace_id,
                trace_id=trace_id,
                task_id=task.id,
                harness_sha=h.sha,
                fixture_sha=self.fixture,
                mode="offline",
                status="ok",
                output=output,
                cost_units=gw.cost_units,
                latency_ms=gw.latency_ms,
                tool_calls=gw.calls,
                live_tool_calls=gw.live_calls,
            )
            pools = [[v["id"] for v in x.output["results"]] for x in gw.recorded]
            observation = SearchObservation(task, pools, list(output.results))
            self.calls += gw.calls
            self.runs[key] = (
                observation,
                ScoredRun(task=task, run=run, score=score_run(task, run)),
            )
        return self.runs[key]

    def observe(self, h, tasks):
        return [self.execute(h, t)[0] for t in tasks]

    def stats(self):
        return {
            "physical_runs": len(self.runs),
            "tool_calls": self.calls,
            "index_scans": self.search.cache_info().misses,
        }
