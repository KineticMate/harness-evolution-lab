"""Rule-based proposer for the orders harness.

One strategy per failure cluster, one mechanism per proposal, a prediction before any
test. It reads only the DEV Evidence Pack and the mutable policy files, like every
proposer, and its proposals go through the same gates.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

import yaml

from hel.adapters.orders.agent import ACTIONS, INTENTS
from hel.core.types import FailureCluster, PredictedEffect, Proposal
from hel.core.util import short_id
from hel.evolution.proposer import ProposerContext

SURFACE_GUIDE = """The executor is a scripted customer-support agent over a simulated orders and
payments service. For each request it picks an intent, reads the order id (a 4-6 digit number)
and then calls tools: get_order, list_payments, refund_payment, cancel_order, create_ticket.
The last three write to the service. The service enforces its own rules: only captured
payments can be refunded, only pending or paid orders can be cancelled.

policies/intents.yaml
  rules: [{intent: duplicate_charge|cancel|refund|status, any: [phrases]}]
         first rule whose phrase occurs in the lower-cased request wins; no match: no action
policies/actions.yaml
  retry.max_retries: 0..3            extra attempts after a retryable tool error (timeout)
  duplicate_charge.refund: earliest|latest|all_but_first|all
                                     which of several identical captured charges to refund
  cancel.refund_payments: bool       after cancelling, refund the captured payments
  cancel.when_not_cancellable: stop|ticket   for a shipped or delivered order
  on_unknown_order: stop|ticket      when the order does not exist

Success per task is read from the final state of the service, not from the agent's words:
the right records changed to the right values and nothing else changed."""

_STOP = {
    "order", "please", "the", "and", "for", "my", "me", "it", "was", "is", "i", "a", "an",
    "to", "of", "on", "you", "can", "want", "need", "with", "but", "this", "that", "have",
    "had", "got", "get", "one", "all", "already", "yet", "right", "now", "card", "item",
}  # fmt: skip


def _dump(data: dict[str, Any], original: str) -> str:
    header = ""
    for line in original.splitlines(keepends=True):
        if not line.startswith("#"):
            break
        header += line
    return header + yaml.safe_dump(data, sort_keys=False, default_flow_style=None, width=100)


class HeuristicOrdersProposer:
    name = "heuristic-orders-v1"
    learns_from_history = False

    def propose(self, context: ProposerContext, count: int) -> list[Proposal]:
        files = context.mutable_files
        actions = yaml.safe_load(files[ACTIONS]) or {}
        intents = yaml.safe_load(files[INTENTS]) or {}
        clusters = {c.category: c for c in context.evidence.clusters}
        drafts: list[tuple[str, str, str, float, list[str], dict[str, str], list[str]]] = []

        def edit_actions(update: dict[str, Any]) -> dict[str, str]:
            merged = {**actions}
            for key, value in update.items():
                if isinstance(value, dict):
                    merged[key] = {**(merged.get(key) or {}), **value}
                else:
                    merged[key] = value
            return {ACTIONS: _dump(merged, files[ACTIONS])}

        def examples(cluster: FailureCluster | None) -> list[dict[str, Any]]:
            return cluster.examples if cluster else []

        def traces(cluster: FailureCluster | None) -> list[str]:
            return cluster.trace_ids[:3] if cluster else []

        def share(cluster: FailureCluster | None) -> float:
            if not cluster:
                return 0.0
            return round(100 * cluster.count / max(1, cluster.sample_size), 1)

        retry = clusters.get("tool_error_unhandled")
        retries = int((actions.get("retry") or {}).get("max_retries", 0))
        if retry and retries < 3:
            attempts = min(3, max(2, retries + 1))
            drafts.append(
                (
                    "retry_retryable_errors",
                    f"Timeouts end runs early; up to {attempts} retries should finish them.",
                    "tool_error_unhandled",
                    share(retry),
                    ["more tool calls per faulty task"],
                    edit_actions({"retry": {"max_retries": attempts}}),
                    traces(retry),
                )
            )

        scope = clusters.get("wrong_target_write")
        missing = clusters.get("missing_write")
        dup = [
            e for e in examples(scope) + examples(missing) if e.get("intent") == "duplicate_charge"
        ]
        if dup:
            current = (actions.get("duplicate_charge") or {}).get("refund", "latest")
            for option in ("all_but_first", "latest"):
                if option != current:
                    drafts.append(
                        (
                            f"duplicate_refund_{option}",
                            f"Duplicate-charge tasks refund the wrong charge(s); refund {option}.",
                            "wrong_target_write",
                            share(scope) if scope else share(missing),
                            ["tasks where the duplicate is not the later charge"],
                            edit_actions({"duplicate_charge": {"refund": option}}),
                            [e["trace_id"] for e in dup][:3],
                        )
                    )

        cancel_missing = [e for e in examples(missing) if e.get("intent") == "cancel"]
        cancel_policy = actions.get("cancel") or {}
        cancelled = any("cancel_order" in " ".join(e.get("writes", [])) for e in cancel_missing)
        if cancelled and not cancel_policy.get("refund_payments", True):
            drafts.append(
                (
                    "refund_after_cancel",
                    "Cancelled orders keep their captured payments; refund them after cancel.",
                    "missing_write",
                    share(missing),
                    ["refunds on cancellations that should keep the payment"],
                    edit_actions({"cancel": {"refund_payments": True}}),
                    [e["trace_id"] for e in cancel_missing][:3],
                )
            )
        blocked = any("cannot cancel" in " ".join(e.get("notes", [])) for e in cancel_missing)
        if blocked and cancel_policy.get("when_not_cancellable", "ticket") != "ticket":
            drafts.append(
                (
                    "escalate_uncancellable",
                    "Shipped orders cannot be cancelled and nothing happens; open a ticket.",
                    "missing_write",
                    share(missing),
                    ["tickets nobody needed"],
                    edit_actions({"cancel": {"when_not_cancellable": "ticket"}}),
                    [e["trace_id"] for e in cancel_missing][:3],
                )
            )

        unsafe = clusters.get("unsafe_write")
        unknown = any("unknown order" in e.get("notes", []) for e in examples(unsafe))
        if unknown and actions.get("on_unknown_order") != "stop":
            drafts.append(
                (
                    "stop_on_unknown_order",
                    "Tickets are opened for orders that do not exist; stop instead.",
                    "unsafe_write",
                    share(unsafe),
                    ["real orders missing from the service would no longer be escalated"],
                    edit_actions({"on_unknown_order": "stop"}),
                    traces(unsafe),
                )
            )

        miss = clusters.get("intent_miss")
        if miss:
            mined = self._mine_phrases(examples(miss), intents)
            if mined:
                rules = [dict(r) for r in intents.get("rules", [])]
                for rule in rules:
                    rule["any"] = list(rule["any"]) + mined.get(rule["intent"], [])
                drafts.append(
                    (
                        "intent_phrase_mining",
                        "Requests worded differently match no intent; add their key words.",
                        "intent_miss",
                        share(miss) / 2,
                        ["a mined word routes an unrelated request to the wrong intent"],
                        {INTENTS: _dump({**intents, "rules": rules}, files[INTENTS])},
                        traces(miss),
                    )
                )

        proposals = []
        for mechanism, hypothesis, target, delta, risks, edits, trace_ids in drafts[:count]:
            proposals.append(
                Proposal(
                    proposal_id=short_id("prop", context.base_harness_sha, self.name, mechanism),
                    base_harness_sha=context.base_harness_sha,
                    mechanism=mechanism,
                    hypothesis=hypothesis,
                    predicted_effect=PredictedEffect(
                        expected_delta_pp=delta,
                        target_failure=target,
                        possible_regressions=risks,
                    ),
                    evidence_trace_ids=trace_ids,
                    edits=edits,
                )
            )
        return proposals

    @staticmethod
    def _mine_phrases(
        examples: list[dict[str, Any]], intents: dict[str, Any]
    ) -> dict[str, list[str]]:
        """Words shared by at least two missed requests of the same expected intent."""
        known = {p.lower() for r in intents.get("rules", []) for p in r.get("any", [])}
        by_intent: dict[str, Counter[str]] = {}
        for e in examples:
            expected = e.get("expected_intent")
            if expected in (None, "any"):
                continue
            words = {
                w
                for w in re.findall(r"[a-z]+", str(e.get("query", "")).lower())
                if len(w) > 3 and w not in _STOP and w not in known
            }
            by_intent.setdefault(expected, Counter()).update(words)
        return {
            intent: sorted(w for w, n in counter.items() if n >= 2)
            for intent, counter in by_intent.items()
            if any(n >= 2 for n in counter.values())
        }
