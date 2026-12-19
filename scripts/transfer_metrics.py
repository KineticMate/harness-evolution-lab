"""Recompute top-five success, lost coverage and pre-ranking retrieval in pairs."""

from collections import Counter

from hel.evolution.repair_verifier import coverage_delta
from scripts.audit_p14b import require, verify_result
from scripts.audit_search_coverage import coverage
from scripts.run_product_search import report
from scripts.run_repair import direct_effect
from scripts.transfer_lab import TransferLab

CONTRASTS = (
    ("base", "joint"),
    ("previous", "guard_only"),
    ("previous", "guarded"),
    ("base", "guarded"),
    ("base", "retrieval"),
    ("guarded", "joint"),
    ("stock", "joint"),
)


def group_profile(tasks, before, after):
    """Report lost groups even on failed pairs. Count removed relevant IDs separately."""
    summary = Counter(
        lost_groups=0, lost_ids=0, empty=0, gained_groups=0, losses=0, wins=0, added_forbidden=0
    )
    for t in tasks:
        a, b = before["rankings"][t.id], after["rankings"][t.id]
        diff = coverage_delta(t, a, b)
        summary.update(
            lost_groups=len(diff["lost_groups"]),
            lost_ids=len(diff["lost_relevant"]),
            empty=int(diff["new_empty"]),
            gained_groups=len(coverage_delta(t, b, a)["lost_groups"]),
            added_forbidden=len((set(b) - set(a)) & set(t.forbidden)),
            losses=int(before["scores"][t.id] > after["scores"][t.id]),
            wins=int(before["scores"][t.id] < after["scores"][t.id]),
        )
    return dict(summary)


def pool_profile(tasks, before, after):
    result = Counter(groups=0, before=0, after=0, gained=0, lost=0, changed_queries=0)
    for t in tasks:
        a, b = set(before[t.id]), set(after[t.id])
        result["changed_queries"] += a != b
        for group in t.relevant_groups:
            x, y = bool(a.intersection(group)), bool(b.intersection(group))
            result.update(
                groups=1,
                before=int(x),
                after=int(y),
                gained=int(y and not x),
                lost=int(x and not y),
            )
    return dict(result)


def safe(profile):
    return not any(profile[key] for key in ("lost_groups", "losses", "added_forbidden", "empty"))


def summarize(out, pins, lock, trials, blocks, direct, tasks, products, pools):
    require(len(tasks) == 60 and len(direct) == len(pins["names"]), "missing direct controls")
    require([b["sha"] for b in direct] == pins["direct"], "direct configuration drift")
    controls = dict(zip(pins["names"], direct, strict=True))
    require(set(pools) == set(controls), "missing retrieval records")
    for name, b in controls.items():
        verify_result(b, tasks, products)
        require(set(pools[name]) == set(b["rankings"]), "pool scope")
        for task_id, ids in pools[name].items():
            require(
                set(b["rankings"][task_id]) <= set(ids) <= products
                and len(ids) == len(set(ids)) <= 20,
                "invalid candidate pool",
            )
    summary = report(out, lock, trials, blocks, tasks, products, pins, n=237, cap=TransferLab.cap)
    by_sha = {}
    for b in [*direct, *blocks]:
        require(by_sha.setdefault(b["sha"], b) == b, "inconsistent rerun")
    summary["direct_passes"] = {name: sum(b["scores"].values()) for name, b in controls.items()}
    summary["effects"] = {}
    for left, right in CONTRASTS:
        a, b = controls[left], controls[right]
        effect = direct_effect(a, b, tasks)
        profile = group_profile(tasks, a, b)
        pool = pool_profile(tasks, pools[left], pools[right])
        effect["passes_gate"] = effect.pop("transfer") and safe(profile) and not pool["lost"]
        summary["effects"][right + "_vs_" + left] = dict(
            **effect, profile=profile, pool=pool, audit=coverage(tasks, products, a, b)
        )
    summary["final_vs_base"] = [
        dict(arm=r["arm"], seed=r["seed"], **group_profile(tasks, controls["base"], b))
        for r, b in zip(lock, blocks, strict=True)
        if r["g"] == 5
    ]
    summary["direct_calls"] = len(direct) * len(tasks)
    summary["discovery_calls"] = sum(pins["discovery"].values())
    summary["total_calls"] = sum(
        summary[k] for k in ("discovery_calls", "training_calls", "test_calls", "direct_calls")
    )
    return summary
