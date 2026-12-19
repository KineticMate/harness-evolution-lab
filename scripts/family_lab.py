"""Extend the shared search menu with an explicit rank-only mutation."""

import yaml

from hel.adapters.search.policies import RETRIEVAL
from hel.core.types import PredictedEffect, Proposal
from hel.core.util import short_id
from scripts.p14b_actions import identity, policies
from scripts.transfer_lab import TransferLab


def with_setting(parent, path, key, value):
    return yaml.safe_dump(
        {**parent.yaml(path), key: value}, sort_keys=False, default_flow_style=None, width=100
    )


class FamilyLab(TransferLab):
    def __init__(self, *args, ranking, **kwargs):
        self.ranking = ranking
        super().__init__(*args, **kwargs)

    def options(self, parent_id):
        options = super().options(parent_id)
        if self.engine == "fixed" or len(self.champions) < 3 or "intent-ranking" in options:
            return options
        parent = self.harnesses[parent_id]
        edit = with_setting(parent, RETRIEVAL, "intent_ranking", self.ranking)
        if identity({**policies(parent), RETRIEVAL: yaml.safe_load(edit)}) not in self.seen:
            options["intent-ranking"] = Proposal(
                proposal_id=short_id("rank", parent.sha, edit),
                base_harness_sha=parent.sha,
                mechanism="intent-ranking",
                hypothesis="Cover distinct requests before filling the top five",
                evidence_trace_ids=[],
                predicted_effect=PredictedEffect(
                    expected_delta_pp=0, target_failure="ranking_miss"
                ),
                edits={RETRIEVAL: edit},
            )
        return options
