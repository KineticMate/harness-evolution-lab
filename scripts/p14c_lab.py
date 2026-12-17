"""Lazy P14.2c lab. Candidate-task execution happens only on an explicit request."""

from __future__ import annotations

from pathlib import Path
from time import monotonic

from hel.core.harness import load_harness
from hel.core.util import write_json
from hel.studies.gear_offline import HARNESS
from scripts.p14_runtime import REPO
from scripts.p14b_actions import actions, identity, policies, vocabulary
from scripts.p14b_lab import CATALOG_DIR, GENERATIONS, Lab
from scripts.p14c_eval import Cache, execute


class LazyLab(Lab):
    """Host boundary shared by hybrid and GEPA controllers.

    A completed candidate may be reused without extra execution.  Caches are
    never shared between candidates, even when their outputs happen to match.
    """

    base = "base"

    def __init__(self, engine: str, seed: int, tasks, folder: Path):
        self.engine, self.seed, self.tasks, self.folder = engine, seed, tasks, folder
        self.families = {task.id: task.family_id for task in tasks}
        self.categories = {task.id: task.category for task in tasks}
        self.harnesses, self.caches, self.blocks, self.packs = {}, {}, {}, {}
        self.disclosed, self.history, self.champions, self.proposals = {}, [], [self.base], {}
        self.seen, self.executions, self.scoring_seconds = set(), [0] * (GENERATIONS + 1), 0.0
        self._record(self.base, 0, None, None, load_harness(REPO / HARNESS))
        self._evaluate(self.base, list(self.families), 0)
        self.terms = vocabulary(self.packs[self.base])

    @property
    def base_sha(self) -> str:
        return self.harnesses[self.base].sha

    def _record(self, key, generation, parent, action, harness):
        signature = identity(policies(harness))
        if signature in self.seen:
            raise ValueError("duplicate candidate policy")
        self.seen.add(signature)
        self.harnesses[key], self.caches[key], self.disclosed[key] = harness, Cache(), set()
        self.history.append(
            {
                "id": key,
                "generation": generation,
                "parent": parent,
                "action": action,
                "sha": harness.sha,
                "policy_sha256": signature,
            }
        )
        # ``Lab.create`` counts admitted candidates through this mapping. The
        # empty receipt becomes a real partial receipt on the first score call.
        self.blocks[key] = {}

    def _generation(self, key: str) -> int:
        return next(item["generation"] for item in self.history if item["id"] == key)

    def _evaluate(self, key, ids, charge_generation):
        start = monotonic()
        result, pack, new_calls = execute(
            self.harnesses[key], self.tasks, CATALOG_DIR, self.caches[key], ids
        )
        self.scoring_seconds += monotonic() - start
        self.executions[charge_generation] += new_calls
        self.blocks[key] = result
        if pack is not None:
            self.packs[key] = pack
        return result

    def scores(self, key, ids):
        if not ids or len(ids) != len(set(ids)):
            raise ValueError("invalid score scope")
        # A parent can be resumed later. Attribute fresh work to the round
        # that requested it rather than to the candidate's birth generation.
        result = self._evaluate(key, ids, len(self.champions))
        self.disclosed[key].update(ids)
        return {task_id: result["scores"][task_id] for task_id in ids}

    def options(self, parent_id):
        if parent_id not in self.proposals:
            self.proposals[parent_id] = actions(self.harnesses[parent_id], self.terms, self.seen)
        return self.proposals[parent_id]

    def complete(self, key):
        """Complete a candidate's public DEV block before a final decision."""
        self.scores(key, list(self.families))
        return self.blocks[key]

    def finish(self, generation, key):
        self.complete(key)
        super().finish(generation, key)

    def finalize(self):
        if len(self.champions) != GENERATIONS + 1:
            raise ValueError("incomplete generations")
        for item in self.history:
            key = item["id"]
            item["observed_tasks"] = len(self.disclosed[key])
            item["executed_tasks"] = len(self.caches[key].scored)
            item.update(
                passes=sum(self.blocks[key]["scores"].values()),
                calls=self.blocks[key]["calls"],
                cost_units=self.blocks[key]["cost_units"],
                rankings_sha256=self.blocks[key]["rankings_sha256"],
            )
        write_json(self.folder / "attempts.json", self.history)
        write_json(self.folder / "champions.json", self.champions)
        write_json(self.folder / "executions.json", {"by_generation": self.executions})
        return [self.harnesses[key] for key in self.champions]
