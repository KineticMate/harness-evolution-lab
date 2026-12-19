"""Post-lock inspection of lost relevance, including on already failing requests."""

from collections import Counter

from scripts.audit_p14b import require, verify_result


def coverage(tasks, products, before, after):
    """Report hidden regressions and isolate the effect of just shortening lists."""
    for block in (before, after):
        verify_result(block, tasks, products)

    lost = []
    empty = []
    prefix_only = 0
    families = set()
    changed = 0
    categories = {}
    for task in tasks:
        key = task.id
        a, b = before["rankings"][key], after["rankings"][key]
        changed += a != b
        if a and not b:
            empty.append(key)
        if any(
            set(group).intersection(a) and not set(group).intersection(b)
            for group in task.relevant_groups
        ):
            lost.append(key)
        prefix = set(a[: len(b)])
        recall = sum(bool(set(g) & prefix) for g in task.relevant_groups) / min(
            5, len(task.relevant_groups)
        )
        prefix_only += int(
            not prefix.intersection(task.forbidden) and recall + 1e-9 >= task.pass_threshold
        )
        if before["scores"][key] < after["scores"][key]:
            families.add(task.family_id)
        group = categories.setdefault(task.category, Counter())
        group["tasks"] += 1
        for label, block in (("parent", before), ("candidate", after)):
            results = set(block["rankings"][key])
            group[label + "_pass"] += block["scores"][key]
            group[label + "_all_groups"] += int(
                all(results.intersection(g) for g in task.relevant_groups)
            )
            group[label + "_forbidden_cases"] += int(bool(results.intersection(task.forbidden)))
    require(sum(v["tasks"] for v in categories.values()) == len(tasks), "inconsistent coverage")
    return dict(
        tasks=len(tasks),
        changed_lists=changed,
        win_families=len(families),
        lost_relevance=sorted(lost),
        new_empty=sorted(empty),
        coverage_hold=bool(lost or empty),
        parent_truncated_to_candidate_lengths=prefix_only,
        categories=categories,
    )
