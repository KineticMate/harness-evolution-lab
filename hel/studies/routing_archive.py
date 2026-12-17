"""Read-only, paired routing counterfactual on the two frozen orders harnesses.

This is a shadow policy over recorded runs only. It has no production eligibility,
model invocation, tool execution, human queue or payment capability.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hel.core.types import TaskInput
from hel.core.util import canonical_json, read_json, sha256_text
from hel.evaluation.statistics import percentile
from hel.studies import model_archive, payment_replies

P10_SHA = "a57dc7576eb66c306fe0893750a6b78d366bf1ebea3752e99eab202f50a74b23"
# Request-time payment intent only. No IDs, labels, archived usage or future outcomes.
STEMS = (
    "zwro",
    "zwró",
    "oddaj",
    "cofn",
    "pobra",
    "wpłat",
    "kart",
    "nadwyż",
    "płat",
    "obciąż",
    "refund",
    "pieni",
)
HARNESS_BLOCKS = ("base", "alt")


@dataclass(frozen=True)
class Observation:
    action_passed: bool
    reply: str
    usage_units: int
    model_calls: int
    model_wall_ms: int

    @property
    def failure(self) -> bool:
        return not self.action_passed or self.reply == "contradicted"


def escalate(query: str) -> bool:
    text = query.casefold()
    return any(stem in text for stem in STEMS)


def _metrics(rows: list[Observation]) -> dict[str, Any]:
    return {
        "requests": len(rows),
        "model_calls": sum(r.model_calls for r in rows),
        "usage_usd": sum(r.usage_units for r in rows) / model_archive.SCALE,
        "model_p95_ms": round(percentile([float(r.model_wall_ms) for r in rows], 0.95), 3),
        "action_failures": sum(not r.action_passed for r in rows),
        "contradicted": sum(r.reply == "contradicted" for r in rows),
        "unknown_reply": sum(r.reply == "review" for r in rows),
        "business_failure_signals": sum(r.failure for r in rows),
        "human_reviews": 0,
        "human_cost_usd": 0,
    }


def compare(
    cheap: list[Observation], strong: list[Observation], flags: list[bool]
) -> dict[str, Any]:
    if not flags or any(type(flag) is not bool for flag in flags):
        raise ValueError("Missing or invalid shadow choices")
    pairs = list(zip(cheap, strong, flags, strict=True))
    routed = [s if flag else h for h, s, flag in pairs]
    added = sum(
        row.failure and not fixed.failure for row, fixed in zip(routed, strong, strict=True)
    )
    unnecessary = sum(flag and not h.failure and h.reply != "review" for h, _, flag in pairs)
    missed = sum(not flag and h.failure for h, _, flag in pairs)
    risk = sum(h.failure for h in cheap)
    # Revert the shadow selector to the fixed comparison arm on any new failure.
    # Otherwise P10 ABSTAIN still prevents rollout.
    fallback = [s for _, s, _ in pairs] if added else None
    return {
        "arms": {
            "fixed_haiku": _metrics(cheap),
            "fixed_sonnet": _metrics(strong),
            "routed": _metrics(routed),
        },
        "handoffs_to_sonnet": sum(flags),
        "handoff_rate": sum(flags) / len(flags),
        "unnecessary_escalations": unnecessary,
        "unnecessary_per_handoff": unnecessary / sum(flags) if sum(flags) else None,
        "missed_risks": missed,
        "missed_per_haiku_failure": missed / risk if risk else None,
        "added_failures_vs_sonnet": added,
        "rollback": "fixed_sonnet_shadow" if added else "no_regression_trigger",
        "fallback": _metrics(fallback) if fallback is not None else None,
        "verdict": "NO_CHANGE",
    }


def _observations(
    root: Path, arm: str, cases: list[dict[str, Any]], task_ids: list[str]
) -> list[Observation]:
    folder = root / arm
    model = model_archive.HAIKU if arm.startswith("oh_h_") else model_archive.SONNET
    rows = [r for f in folder.glob("batch-*.json") for r in read_json(f)]
    by_task = {r["task"]: r for r in rows}
    if len(rows) != len(by_task) or set(by_task) != set(task_ids):
        raise ValueError("Unpaired archived observations")
    result = []
    for index, (tid, case) in enumerate(zip(task_ids, cases, strict=True), 1):
        if case["ordinal"] != index:
            raise ValueError("Mismatched audit order")
        directory = folder / "store/runs" / by_task[tid]["run"]
        tokens, wait, _ = model_archive._trace(
            directory / "cassette.jsonl", model, read_json(directory / "run.json")["tool_calls"]
        )
        units = sum(model_archive._price(model, pair) * n for pair, n in tokens.items())
        result.append(
            Observation(case["action_success"], case["reply_status"], units, tokens.total(), wait)
        )
    return result


def replay(root: Path) -> dict[str, Any]:
    plan = read_json(root / "oh-plan.json")
    if sha256_text(canonical_json(plan)) != payment_replies.PLAN_SHA:
        raise ValueError("Unknown frozen traffic")
    requests = [TaskInput(task_id=t["id"], query=t["query"]) for t in plan["dataset"]]
    flags = [escalate(t.query) for t in requests]
    # Only after routing is frozen, open observations and reconcile the P10 ledger.
    archive = model_archive.audit(root)
    if sha256_text(canonical_json(archive)) != P10_SHA or archive["recommendation"] != "ABSTAIN":
        raise ValueError("P10 evidence drift")
    audit = payment_replies.audit(root)
    blocks = {}
    cheap, strong = [], []
    for block in HARNESS_BLOCKS:
        arms = []
        for model in ("h", "s"):
            arm = f"oh_{model}_{block}"
            rows = _observations(
                root, arm, audit["arms"][arm]["cases"], [t.task_id for t in requests]
            )
            metrics = _metrics(rows)
            cell = archive["cells"][arm]
            if (
                metrics["usage_usd"] != cell["usage_usd"]
                or metrics["model_calls"] != cell["model_requests"]
            ):
                raise ValueError("Archived model accounting mismatch")
            arms.append(rows)
        blocks[block] = compare(arms[0], arms[1], flags)
        cheap.extend(arms[0])
        strong.extend(arms[1])
    totals = compare(cheap, strong, flags * len(HARNESS_BLOCKS))
    return {
        "schema": "p11-orders-shadow-v1",
        "split": "selection",
        "study": "retrospective_only",
        "traffic_plan_sha256": payment_replies.PLAN_SHA,
        "p10_sha256": P10_SHA,
        "policy_sha256": sha256_text(canonical_json({"stems": STEMS, "flags": flags})),
        "unique_families": len({t["family_id"] for t in plan["dataset"]}),
        "blocks": blocks,
        "pooled": totals,
        "additional_spend_usd": 0,
        "deployment_authorized": False,
        "p10": "ABSTAIN",
    }
