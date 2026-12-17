"""One independent, budgeted offline search. No challenge inputs reach a Lab."""

from __future__ import annotations

import shutil
from pathlib import Path
from time import monotonic

from hel.core.harness import load_harness
from hel.core.util import canonical_json, write_json
from hel.evolution.patcher import materialize
from hel.studies.gear_offline import HARNESS
from scripts.p14_runtime import REPO, receive, send, stage_sources, worker
from scripts.p14b_actions import actions, identity, policies, vocabulary
from scripts.p14b_eval import evaluate

GEAR = "8759626a91fbaf8955696489fff9e57427032d6a"
ARMS = ("hel", "gear", "random")
SEEDS = (11, 29, 47, 71, 97)
GENERATIONS = 5
WIDTH = 3
CATALOG_DIR = REPO / "datasets/search-v1"


def stage(gear: Path, temp: Path):
    code = temp / "code"
    stage_sources(gear.resolve(), GEAR, code)
    (temp / "canary").touch()
    # Reuse the reviewed P14 macOS profile and canaries with a different entry point.
    (code / "scripts/p14_worker.py").rename(code / "scripts/p14_isolation.py")
    shutil.copyfile(REPO / "scripts/p14b_worker.py", code / "scripts/p14_worker.py")
    for source in [
        "scripts/p14b_hel.py",
        "scripts/p14b_gepa.py",
        "hel/adapters/search/proposer.py",
        "hel/adapters/search/text.py",
        "hel/adapters/search/policies.py",
        "hel/evolution/proposer.py",
    ]:
        dst = code / source
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / source, dst)
    if any(p.is_symlink() for p in code.rglob("*")):
        raise ValueError("unexpected link in worker sources")
    return code


class Lab:
    def __init__(self, engine, seed, tasks, folder):
        self.engine = engine
        self.seed = seed
        self.tasks = tasks
        self.folder = folder
        self.harnesses = {}
        self.blocks = {}
        self.packs = {}
        self.seen = set()
        self.disclosed = {}
        self.history = []
        self.champions = ["base"]
        self.proposals = {}
        self.scoring_seconds = 0.0
        self._record("base", 0, None, None, load_harness(REPO / HARNESS))
        # Fixed per trial. Re-mining from a partially disclosed GEPA parent would
        # expose unobserved DEV outcomes through the available edits.
        self.terms = vocabulary(self.packs["base"])

    def _record(self, key, generation, parent, action, harness):
        signature = identity(policies(harness))
        if signature in self.seen:
            raise ValueError("duplicate candidate")
        self.seen.add(signature)
        self.harnesses[key] = harness
        self.disclosed[key] = set()
        row = {
            "id": key,
            "generation": generation,
            "parent": parent,
            "action": action,
            "sha": harness.sha,
            "policy_sha256": signature,
        }
        self.history.append(row)
        write_json(self.folder / "attempts.json", self.history)
        start = monotonic()
        result, pack = evaluate(harness, self.tasks, CATALOG_DIR, feedback=True)
        self.scoring_seconds += monotonic() - start
        self.blocks[key] = result
        self.packs[key] = pack
        row.update(
            passes=sum(result["scores"].values()),
            calls=result["calls"],
            cost_units=result["cost_units"],
            rankings_sha256=result["rankings_sha256"],
        )
        write_json(self.folder / "attempts.json", self.history)

    def options(self, parent_id):
        if parent_id not in self.proposals:
            self.proposals[parent_id] = actions(self.harnesses[parent_id], self.terms, self.seen)
        return self.proposals[parent_id]

    def scores(self, key, ids):
        if not ids or len(ids) != len(set(ids)):
            raise ValueError("invalid scope")
        values = {k: self.blocks[key]["scores"][k] for k in ids}
        self.disclosed[key].update(ids)
        return values

    def create(self, generation, parent_id, candidate_id, action):
        if (
            type(generation) is not int
            or generation != len(self.champions)
            or generation > GENERATIONS
            or len(self.blocks) > generation * WIDTH
            or not isinstance(candidate_id, str)
            or not candidate_id
            or candidate_id in self.blocks
            or not self.disclosed[parent_id]
        ):
            raise ValueError("unauthorized generation, parent or candidate budget")
        options = self.options(parent_id)
        proposal = options[action]
        candidate = materialize(self.harnesses[parent_id], proposal)
        if not candidate.ok:
            raise ValueError(candidate.errors)
        self._record(candidate_id, generation, parent_id, action, candidate.harness)
        self.history[-1]["available"] = sorted(options)
        self.proposals.clear()
        return candidate.harness.sha

    def finish(self, generation, key):
        if (
            generation != len(self.champions)
            or len(self.blocks) != generation * WIDTH + 1
            or len(self.disclosed[key]) != len(self.tasks)
        ):
            raise ValueError("incomplete generation or finalist")
        self.champions.append(key)

    def handle(self, op, args):
        if op == "scores":
            return self.scores(*args)
        if op == "options":
            return {k: p.model_dump() for k, p in self.options(*args).items()}
        if op == "create":
            return self.create(*args)
        if op == "finish":
            return self.finish(*args)
        if op in ("harness", "evidence"):
            (key,) = args
            if len(self.disclosed[key]) != len(self.tasks):
                raise ValueError("incomplete diagnosis")
            if op == "evidence":
                return self.packs[key].model_dump()
            h = self.harnesses[key]
            return {"manifest": h.manifest.model_dump(), "sha": h.sha, "files": h.files}
        raise ValueError("unsupported operation")

    def search(self, code, root):
        root.mkdir()
        with worker(self.engine, code, root) as proc:
            send(
                proc,
                canonical_json(
                    {
                        "seed": self.seed,
                        "sha": self.harnesses["base"].sha,
                        "families": {t.id: t.family_id for t in self.tasks},
                        "categories": {t.id: t.category for t in self.tasks},
                    }
                ),
            )
            for _ in range(1500):
                request = receive(proc)
                op, args = request["op"], request["args"]
                if op == "done":
                    (metadata,) = args
                    break
                send(proc, canonical_json(self.handle(op, args)))
            else:
                raise ValueError("excessive controller requests")
            if proc.wait() != 0 or proc.stdout.read(1):
                raise ValueError("controller exit")
        if len(self.champions) != GENERATIONS + 1 or len(self.blocks) != 1 + WIDTH * GENERATIONS:
            raise ValueError("unequal generation budget")
        for record in self.history:
            record["observed_tasks"] = len(self.disclosed[record["id"]])
        write_json(self.folder / "controller.json", metadata)
        write_json(self.folder / "training.json", self.blocks)
        write_json(self.folder / "champions.json", self.champions)
        write_json(self.folder / "attempts.json", self.history)
        return [self.harnesses[k] for k in self.champions]
