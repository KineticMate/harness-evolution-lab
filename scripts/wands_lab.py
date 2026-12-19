"""One DEV proposer, three search controllers, and a frozen two-step control."""

from dataclasses import asdict

import yaml

from hel.adapters.search.policies import RETRIEVAL, REWRITE
from hel.core.types import EvidencePack
from hel.core.util import read_json
from hel.evolution.execution_search import compare, diagnosis, execution_edits, shortlist
from hel.evolution.patcher import materialize
from scripts.p14_runtime import REPO
from scripts.p14b_actions import actions, identity, policies
from scripts.product_lab import ProductLab
from scripts.run_p14b import digest

FIXED = "56297c0cb74d0e9197395932aaf1e7e3346b0eef2d90c3c49b683b4cfbf81992"
ARCHIVE = REPO / "docs/research/product-external/frozen.json"


class Discovery:
    extended = False

    def __init__(self, world, tasks):
        self.world = world
        self.tasks = tasks
        self.terms = yaml.safe_load(read_json(ARCHIVE)[FIXED][REWRITE])["expansions"]
        self.menus = {}
        self.probes = {}
        self.receipts = {}

    def menu(self, h, allow):
        if (h.sha, allow) not in self.menus:
            observed = self.world.observe(h, self.tasks)
            evidence = diagnosis(observed)
            cfg = policies(h)
            offers = actions(h, self.terms, set())
            rank = {**cfg[RETRIEVAL], "intent_ranking": "coverage"}
            name = "intent-ranking"
            offers[name] = next(iter(offers.values())).model_copy(
                update={
                    "proposal_id": "intent-" + h.short_sha,
                    "mechanism": name,
                    "hypothesis": "Test term coverage ranking",
                    "edits": {RETRIEVAL: yaml.safe_dump(rank, sort_keys=False)},
                }
            )
            if allow:
                offers.update(execution_edits(h, evidence, extended=self.extended))
            self.receipts.setdefault(h.sha, {"diagnosis": asdict(evidence), "probes": {}})
            used = {identity(cfg)}
            menu = {}
            for action, edit in offers.items():
                sig = identity(
                    {**cfg, **{path: yaml.safe_load(text) for path, text in edit.edits.items()}}
                )
                if sig not in used:
                    menu[action] = (sig, edit)
                    used.add(sig)
            self.menus[h.sha, allow] = menu
        return self.menus[h.sha, allow]

    def profile(self, h, proposal):
        key = (h.sha, proposal.mechanism)
        if key not in self.probes:
            candidate = materialize(h, proposal)
            if not candidate.ok:
                raise ValueError(candidate.errors)
            after = self.world.observe(candidate.harness, self.tasks)
            probe = compare(self.world.observe(h, self.tasks), after)
            self.probes[key] = probe
            self.receipts[h.sha]["probes"][proposal.mechanism] = {
                "sha": candidate.harness.sha,
                **asdict(probe),
            }
        return self.probes[key]


class WandsLab(ProductLab):
    def __init__(self, arm, seed, dev, folder, discovery):
        self.discovery = discovery
        self.allow = arm != "ablation"
        self.by_id = {t.id: t for t in dev.tasks}
        self.slates = []
        self.probed = set()
        self.cap = 16 * len(dev.tasks)
        if {t.family_id for t in discovery.tasks}.intersection(t.family_id for t in dev.tasks):
            raise ValueError("DEV panels must not share families")
        super().__init__("current" if arm == "ablation" else arm, seed, dev, folder)

    def _evaluate(self, key, ids, charge_generation):
        scored = self.caches[key].scored
        h = self.harnesses[key]
        for task_id in ids:
            if task_id not in scored:
                if sum(self.executions) >= self.cap:
                    raise ValueError("budget exceeded")
                scored[task_id] = self.discovery.world.execute(h, self.by_id[task_id])[1]
                self.executions[charge_generation] += 1
        rankings = {i: r.run.output.results for i, r in scored.items()}
        block = dict(
            scores={i: int(r.score.success) for i, r in scored.items()},
            rankings=rankings,
            rankings_sha256=digest(rankings),
            calls=sum(r.run.tool_calls for r in scored.values()),
            cost_units=round(sum(r.run.cost_units for r in scored.values()), 6),
        )
        self.blocks[key] = block
        if key == self.base and key not in self.packs:
            self.packs[key] = EvidencePack(
                harness_sha=h.sha,
                dataset=self.dev.describe(),
                baseline_metrics={"success": self.passes(block) / len(scored)},
                clusters=[],
                constraints={},
            )
        return block

    def options(self, parent_id):
        h = self.harnesses[parent_id]
        if self.engine == "fixed":
            return actions(h, self.discovery.terms, self.seen)
        menu = self.discovery.menu(h, self.allow)
        self.probed.add(h.sha)
        return {k: p for k, (sig, p) in menu.items() if sig not in self.seen}

    def slate(self, parent_id):
        h = self.harnesses[parent_id]
        profiles = {k: self.discovery.profile(h, p) for k, p in self.options(parent_id).items()}
        choice = shortlist(profiles, self.seed)
        for k in profiles:
            self.probed.add(self.discovery.receipts[h.sha]["probes"][k]["sha"])
        self.slates.append(
            dict(parent=h.sha, g=len(self.champions), considered=sorted(profiles), selected=choice)
        )
        return choice

    def probe_counts(self):
        requests = len(self.probed) * len(self.discovery.tasks)
        calls = sum(
            len(r.pools)
            for sha in self.probed
            for r in self.discovery.world.observe(
                self.discovery.world.policies[sha], self.discovery.tasks
            )
        )
        return dict(probe_requests=requests, probe_calls=calls)

    def handle(self, op, args):
        if op == "slate" or (op == "options" and self.engine != "gear"):
            return self.slate(*args)
        return super().handle(op, args)
