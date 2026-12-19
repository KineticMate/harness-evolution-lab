"""Promote checkpoints only after search ends, without feeding any grades back."""

from collections import Counter
from dataclasses import asdict

from hel.evolution.family_gate import family_folds, review_change
from scripts.audit_p14b import require, verify_result
from scripts.run_p14b import digest, label_signature
from scripts.transfer_metrics import group_profile


def select(lock, base, anchors, validation, blocks):
    """Select by prefix in each independent trial. Carry the last approved policy."""
    result = []
    previous = {}
    reviews = {}
    ids = {t.id for t in anchors + validation}
    expected = Counter()
    require(bool(lock) and base in blocks, "missing checkpoints or fallback")
    for row in lock:
        key = row["arm"], row["seed"]
        require(
            type(row["g"]) is int and row["g"] == expected[key] and row["g"] <= 5,
            "invalid generation order",
        )
        expected[key] += 1
        require(row["sha"] in blocks, "missing policy grades")
        if row["g"] == 0:
            require(row["sha"] == lock[0]["sha"], "inconsistent starting harness")
        candidate = row["sha"]
        parent = previous.get(key, base)
        if row["g"] == 0:
            action, selected = "start", candidate
            detail = None
        elif candidate == parent:
            action, selected = "unchanged", parent
            detail = None
        else:
            pair = parent, candidate
            if pair not in reviews:
                before, after = [{i: blocks[sha]["rankings"][i] for i in ids} for sha in pair]
                reviews[pair] = review_change(anchors, validation, before, after)
            review = reviews[pair]
            detail = digest(asdict(review))
            action, selected = ("allow", candidate) if review.accepted else ("hold", parent)
        if row["g"]:
            previous[key] = selected
        result.append(
            dict(
                arm=key[0],
                seed=key[1],
                g=row["g"],
                raw=candidate,
                reference=parent,
                selected=selected,
                action=action,
                review=detail,
            )
        )
    return result, {digest(asdict(r)): asdict(r) for r in reviews.values()}


def split_panel(block, tasks):
    return {k: {t.id: block[k][t.id] for t in tasks} for k in ("scores", "rankings")}


def gate(lock, base, anchors, validation, results, products):
    """Measure out-of-fold decisions as well as the final full-panel decision."""
    tasks = anchors + validation
    blocks = {b["sha"]: b for b in results}
    require(len(blocks) == len(results), "duplicate gate replay")
    require(
        not set(map(label_signature, anchors)) & set(map(label_signature, validation)),
        "training and validation judgments overlap",
    )
    for block in results:
        verify_result(block, tasks, products)
    require(base in blocks, "missing installed policy")
    reference = blocks[base]["rankings"]
    review_change(anchors, validation, reference, reference)
    folds = family_folds(validation)
    decisions, reviews = select(lock, base, anchors, validation, blocks)
    held = []
    for fold in sorted(set(folds.values())):
        train = [t for t in validation if folds[t.family_id] != fold]
        test = [t for t in validation if folds[t.family_id] == fold]
        chosen, _ = select(lock, base, anchors, train, blocks)
        for row in chosen:
            if row["g"] != 5:
                continue
            raw, selected = [split_panel(blocks[row[k]], test) for k in ("raw", "selected")]
            held.append(
                dict(
                    fold=fold,
                    arm=row["arm"],
                    seed=row["seed"],
                    selected=row["selected"],
                    raw=row["raw"],
                    size=len(test),
                    raw_passes=sum(raw["scores"].values()),
                    selected_passes=sum(selected["scores"].values()),
                    vs_base=group_profile(test, split_panel(blocks[base], test), selected),
                    vs_raw=group_profile(test, raw, selected),
                )
            )
    return dict(decisions=decisions, reviews=reviews, folds=folds, held=held)
