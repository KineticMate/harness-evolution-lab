"""Offer the verified retrieval edit to every optimizer from G2 onwards."""

import yaml

from hel.adapters.search.policies import REWRITE
from hel.core.types import PredictedEffect, Proposal
from hel.core.util import short_id
from scripts.p14b_actions import identity, policies
from scripts.repair_lab import RepairLab


class TransferLab(RepairLab):
    cap = 2700

    def __init__(self, *args, rewrite, **kwargs):
        self.rewrite = rewrite
        super().__init__(*args, **kwargs)

    def options(self, parent_id):
        options = super().options(parent_id)
        if self.engine == "fixed" or len(self.champions) < 2 or "learned-retrieval" in options:
            return options
        parent = self.harnesses[parent_id]
        signature = identity({**policies(parent), REWRITE: yaml.safe_load(self.rewrite)})
        if signature not in self.seen and not any(
            p.edits.get(REWRITE)
            and yaml.safe_load(p.edits[REWRITE]) == yaml.safe_load(self.rewrite)
            for p in options.values()
        ):
            options["learned-retrieval"] = Proposal(
                proposal_id=short_id("retrieve", parent.sha, self.rewrite),
                base_harness_sha=parent.sha,
                mechanism="learned-retrieval",
                hypothesis="Apply the DEV retrieval repair on this parent",
                evidence_trace_ids=[],
                predicted_effect=PredictedEffect(
                    expected_delta_pp=0, target_failure="retrieval_miss"
                ),
                edits={REWRITE: self.rewrite},
            )
        return options
