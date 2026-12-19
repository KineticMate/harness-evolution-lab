"""Product Search DEV only. Execute and count each (policy, task) once per trial."""

import os
import shutil
from pathlib import Path
from unittest.mock import patch

from hel.adapters.search.agent import SearchAdapter
from hel.core.util import canonical_json, read_json, write_json, write_jsonl
from hel.evolution.patcher import Candidate
from hel.evolution.progress import ProgressWindow
from hel.evolution.screening import Screening, _profile, screen
from scripts.p14_runtime import REPO, receive, send, worker
from scripts.p14b_lab import GENERATIONS, WIDTH, stage
from scripts.p14c_lab import LazyLab
from scripts.run_p14b import digest

ARMS = ("fixed", "current", "adaptive", "gear")
CAP = 1200
TIE_PAIRS = 18


def stage_product(gear: Path, temp: Path, *, cap=CAP) -> Path:
    code = stage(gear, temp)
    (code / "scripts/p14_worker.py").rename(code / "scripts/p14b_worker.py")
    shutil.copyfile(REPO / "scripts/product_worker.py", code / "scripts/p14_worker.py")
    for rel in ("hel/evolution/search_proposer.py", "scripts/product_proposer.py"):
        shutil.copyfile(REPO / rel, code / rel)
    # Change only the budget and matching receipt in our staged historical
    # adapter. The pinned upstream GEPA and archived P14 sources are immutable.
    driver = code / "scripts/p14b_gepa.py"
    source = driver.read_text()
    if source.count("16 * len(task_ids)") != 2:
        raise ValueError("Unexpected GEPA budget interface")
    driver.write_text(source.replace("16 * len(task_ids)", str(cap)))
    return code


class ProductLab(LazyLab):
    cap = CAP

    def __init__(self, arm, seed, dev, folder):
        if dev.split != "dev" or arm not in ARMS:
            raise ValueError("Expected a Product Search policy and DEV data")
        self.dev = dev
        self.progress = ProgressWindow(2, 1.0)
        self.audits = []
        self.stop = None
        super().__init__(arm, seed, dev.tasks, folder)
        # GEAR owns its initial disclosure via its original protocol.
        if arm != "gear":
            self.disclosed[self.base].update(self.families)

    def _evaluate(self, key, ids, charge_generation):
        missing = set(ids) - self.caches[key].scored.keys()
        if sum(self.executions) + len(missing) > self.cap:
            raise ValueError("Training budget exceeded")
        return super()._evaluate(key, ids, charge_generation)

    def _round(self, g, parent, actions):
        fixed = self.engine == "fixed"
        if self.stop or g != len(self.champions) or parent != self.champions[-1]:
            raise ValueError("Invalid parent or generation")
        if fixed and actions != [["constraint-filter"], ["mined-expansions"]][g - 1]:
            raise ValueError("Unexpected fixed policy")
        if len(actions) != (1 if fixed else WIDTH) or len(set(actions)) != len(actions):
            raise ValueError("Invalid proposal slate")
        candidates = []
        for i, action in enumerate(actions):
            key = f"g{g}-c{i}"
            proposal = self.options(parent)[action].model_copy(update={"proposal_id": key})
            self.create(g, parent, key, action)
            candidates.append(Candidate(proposal, self.harnesses[key]))
        before = self.caches[parent].scored
        if len(before) != len(self.tasks):
            raise ValueError("Partial parent")
        adaptive = self.engine == "adaptive"
        if fixed:
            leader = candidates[0].proposal.proposal_id
            self.complete(leader)
            audit = {"candidate_task_pairs": len(self.tasks), "kept": [leader]}
        else:

            def profile(key, ids):
                # Called on demand, with no view of unrequested labels.
                self.scores(key, ids)
                after = self.caches[key].scored
                return _profile([after[i] for i in ids], [before[i] for i in ids])

            kept, audit = screen(
                Screening("adaptive" if adaptive else "hybrid", keep=1, seed=self.seed),
                candidates,
                self.dev,
                [before[t.id] for t in self.tasks],
                replay=profile,
                extra_pairs=TIE_PAIRS if adaptive else 0,
            )
            leader = parent
            for key in kept:
                if self.passes(self.complete(key)) > self.passes(self.blocks[parent]):
                    leader = key
        if self.executions[g] != audit["candidate_task_pairs"]:
            raise ValueError("Screening and physical execution counts differ")
        self.audits.append(audit)
        delta = self.passes(self.blocks[leader]) - self.passes(self.blocks[parent])
        self.champions.append(leader)
        if fixed and g == 2:
            self.stop = "fixed_complete"
        if adaptive and self.progress.observe(100 * delta / len(self.tasks)):
            self.stop = "low_dev_progress"
        return {"leader": leader, "stop": self.stop, "net_dev_wins": delta}

    @staticmethod
    def passes(block):
        return sum(block["scores"].values())

    def plan(self, code, root):
        if self.engine == "gear":
            return self.search(code, root)
        root.mkdir()
        with worker(self.engine, code, root) as proc:
            hello = dict(
                seed=self.seed,
                sha=self.base_sha,
                families=self.families,
                categories=self.categories,
            )
            send(proc, canonical_json(hello))
            for _ in range(100):
                req = receive(proc)
                op, args = req["op"], req["args"]
                if op == "done":
                    (metadata,) = args
                    break
                if op == "round":
                    reply = self._round(*args)
                elif op in {"options", "harness", "evidence"} and args == [self.champions[-1]]:
                    reply = self.handle(op, args)
                else:
                    raise ValueError("Unexpected controller request")
                send(proc, canonical_json(reply))
            else:
                raise ValueError("Too many controller requests")
            if proc.wait() or proc.stdout.read(1):
                raise ValueError("Controller did not exit cleanly")
        if not self.stop and len(self.champions) != GENERATIONS + 1:
            raise ValueError("Premature termination")
        if self.engine == "fixed" and self.stop != "fixed_complete":
            raise ValueError("Missing second rule")
        # Carry forward the final leader for scoring, never invent a training round.
        self.champions.extend([self.champions[-1]] * (GENERATIONS + 1 - len(self.champions)))
        write_json(self.folder / "screening.json", self.audits)
        write_json(self.folder / "controller.json", metadata)
        write_json(self.folder / "training.json", self.blocks)
        return self.finalize()


def train_trial(out, code, arm, seed, dev, *, lab_class=ProductLab, **kwargs):
    folder = out / arm / str(seed)
    folder.mkdir(parents=True, exist_ok=False)
    actual = []
    original = SearchAdapter.run

    def counted(self, task, harness, *args, **kwargs):
        if len(actual) >= lab_class.cap:
            raise ValueError("Physical execution limit reached")
        actual.append((harness.sha, task.task_id))
        return original(self, task, harness, *args, **kwargs)

    store = str(folder / "store")
    with patch.dict(os.environ, HEL_ARTIFACTS=store), patch.object(SearchAdapter, "run", counted):
        lab = lab_class(arm, seed, dev, folder, **kwargs)
        leaders = lab.plan(code, code.parent / f"{arm}-{seed}")
    expected = {(lab.harnesses[k].sha, i) for k, ids in lab.disclosed.items() for i in ids}
    if (
        set(actual) != expected
        or len(expected) != len(actual)
        or sum(lab.executions) != len(actual)
    ):
        raise ValueError("Physical call counter mismatch")
    if arm == "gear" and read_json(folder / "controller.json")["evaluations_used"] != len(actual):
        raise ValueError("GEPA budget mismatch")
    write_jsonl(folder / "actual.jsonl", actual)
    records = {r["id"]: r for r in lab.history}
    trials = []
    for g, (key, h) in enumerate(zip(lab.champions, leaders, strict=True)):
        block = lab.blocks[key]
        if len(block["scores"]) != len(dev.tasks):
            raise ValueError("Incomplete checkpoint")
        trials.append(
            dict(
                arm=arm,
                seed=seed,
                g=g,
                leader=key,
                sha=h.sha,
                dev=lab.passes(block),
                charge=lab.executions[g],
                calls=sum(lab.executions[: g + 1]),
                decision=(
                    "start"
                    if not g
                    else "carry"
                    if not lab.executions[g]
                    else "retain"
                    if key == lab.champions[g - 1]
                    else records[key]["action"]
                ),
            )
        )
    receipt = dict(
        arm=arm,
        seed=seed,
        actual=len(actual),
        counter_sha256=digest(actual),
        stop=lab.stop or "max_rounds",
        executions=lab.executions,
        catalog_calls=sum(b["calls"] for b in lab.blocks.values()),
        simulated_cost=round(sum(b["cost_units"] for b in lab.blocks.values()), 6),
    )
    write_json(folder / "receipt.json", receipt)
    return trials, leaders, receipt
