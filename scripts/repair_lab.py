"""One shared DEV-learned policy, no task labels or case-specific hints in the menu."""

import yaml

from hel.adapters.search.policies import CONSTRAINTS
from hel.core.types import PredictedEffect, Proposal
from hel.core.util import short_id
from scripts.p14b_actions import identity, policies
from scripts.product_lab import ProductLab


class RepairLab(ProductLab):
    cap = 2100

    def __init__(self, arm, seed, dev, folder, *, repair):
        self.repair = repair
        super().__init__(arm, seed, dev, folder)

    def options(self, parent_id):
        options = super().options(parent_id)
        if self.engine == "fixed" or "induced-span" in options:
            return options
        parent = self.harnesses[parent_id]
        signature = identity({**policies(parent), CONSTRAINTS: yaml.safe_load(self.repair)})
        if signature not in self.seen:
            options["induced-span"] = Proposal(
                proposal_id=short_id("span", parent.sha, self.repair),
                base_harness_sha=parent.sha,
                mechanism="induced-span",
                hypothesis="Apply the admitted DEV rule on this parent",
                evidence_trace_ids=[],
                predicted_effect=PredictedEffect(
                    expected_delta_pp=0, target_failure="constraint_lost"
                ),
                edits={CONSTRAINTS: self.repair},
            )
        return options
