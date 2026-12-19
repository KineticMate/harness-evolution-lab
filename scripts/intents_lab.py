"""Two-stage probe allocation and stopping on paired Product Search DEV families."""

from dataclasses import asdict

import yaml

from hel.adapters.search.policies import RETRIEVAL
from hel.evolution.execution_search import compare, shortlist
from hel.evolution.patcher import materialize
from hel.evolution.probe_budget import pilot, stop_reason, survivors
from scripts.wands_lab import Discovery, WandsLab


class IntentDiscovery(Discovery):
    extended = True

    def __init__(self, world, tasks):
        super().__init__(world, tasks)
        self.sample = pilot(tasks)
        self.candidates = {}

    def measure(self, h, proposal, *, full):
        key = (h.sha, proposal.mechanism)
        if key not in self.candidates:
            candidate = materialize(h, proposal)
            if not candidate.ok:
                raise ValueError(candidate.errors)
            self.candidates[key] = candidate.harness
        other = self.candidates[key]
        tasks = self.tasks if full else self.sample
        if (*key, full) not in self.probes:
            result = compare(self.world.observe(h, tasks), self.world.observe(other, tasks))
            self.probes[(*key, full)] = result
            record = self.receipts[h.sha]["probes"].setdefault(
                proposal.mechanism, dict(sha=other.sha)
            )
            record["full" if full else "pilot"] = asdict(result)
        return other.sha, self.probes[(*key, full)]


class IntentLab(WandsLab):
    def __init__(self, arm, seed, dev, folder, discovery):
        self.without_intents = arm == "ablation"
        self.small = set()
        self.gains = []
        super().__init__(arm, seed, dev, folder, discovery)
        # Disable only the new split strategies in the matched control.
        self.allow = True

    def options(self, parent_id):
        choices = super().options(parent_id)
        if self.without_intents:

            def allowed(edit):
                policy = yaml.safe_load(edit.edits.get(RETRIEVAL, "{}"))
                return policy.get("execution", {}).get("split") not in {"intent", "catalog"}

            return {k: p for k, p in choices.items() if allowed(p)}
        return choices

    def slate(self, parent_id):
        h = self.harnesses[parent_id]
        menu = self.options(parent_id)

        def probe(name, full):
            sha, profile = self.discovery.measure(h, menu[name], full=full)
            (self.probed if full else self.small).add(sha)
            return profile

        cheap = {k: probe(k, False) for k in menu}
        finalists = survivors(cheap, self.seed, min(8, len(cheap)))
        profiles = {k: probe(k, True) for k in finalists}
        selected = shortlist(profiles, self.seed)
        self.slates.append(
            dict(
                parent=h.sha,
                g=len(self.champions),
                considered=sorted(menu),
                finalists=finalists,
                selected=selected,
            )
        )
        return selected

    def _round(self, g, parent, actions):
        result = super()._round(g, parent, actions)
        if self.engine != "fixed":
            self.gains.append(result["net_dev_wins"])
            self.stop = self.stop or stop_reason(self.gains)
            result["stop"] = self.stop
        return result

    def probe_counts(self):
        counts = super().probe_counts()
        partial = self.small - self.probed
        counts["full_menu_requests"] = counts["probe_requests"] + len(partial) * len(
            self.discovery.tasks
        )
        counts["probe_requests"] += len(partial) * len(self.discovery.sample)
        counts["probe_calls"] += sum(
            len(o.pools)
            for sha in partial
            for o in self.discovery.world.observe(
                self.discovery.world.policies[sha], self.discovery.sample
            )
        )
        return counts
