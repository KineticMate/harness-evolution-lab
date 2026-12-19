from dataclasses import asdict

import pytest

from hel.core.types import Task
from hel.evolution.family_gate import family_folds, review_change
from scripts.family_selection import select


def task(name, family):
    return Task(
        id=name,
        family_id=family,
        category="search",
        query=name,
        dataset_version="1",
        relevant_groups=[["a", "b"], ["c"]],
        forbidden=["x", "y"],
        split="dev",
    )


def panel():
    anchors = [task("old", "anchor")]
    valid = [task(str(i), str(i // 2)) for i in range(10)]
    before = {t.id: ["a"] for t in anchors + valid}
    return anchors, valid, before


def test_two_paraphrases_do_not_count_as_two_independent_repairs():
    old, valid, a = panel()
    b = {**a, "0": ["a", "c"], "1": ["a", "c"]}
    r = review_change(old, valid, a, b)
    assert not r.accepted and r.worst_leave_one_out == 0
    assert r.reasons == ("insufficient_family_support",)
    b["3"] = ["b", "c"]
    r = review_change(old, valid, a, b)
    assert r.accepted and r.worst_leave_one_out == 1
    assert r.lost_relevant_ids == 1


@pytest.mark.parametrize("key", ["old", "5"])
@pytest.mark.parametrize(
    "before,after,reason",
    [
        (["a"], ["c"], "lost_group"),
        (["a"], [], "new_empty"),
        (["a", "x"], ["a", "y"], "new_forbidden"),
        (["a", "c"], ["c"], "regression"),
    ],
)
def test_gain_does_not_hide_harm(key, before, after, reason):
    old, valid, a = panel()
    a[key] = before
    b = {**a, "0": ["a", "c"], "2": ["b", "c"], key: after}
    r = review_change(old, valid, a, b)
    assert not r.accepted and r.violations[reason] == [key]


def test_folds_and_fail_closed():
    old, valid, a = panel()
    f = family_folds(valid)
    assert f == family_folds(valid[::-1]) and sorted(f.values()) == list(range(5))
    for malformed in (a | {"extra": []}, {}, a | {"0": ["a", "a"]}):
        with pytest.raises(ValueError):
            review_change(old, valid, a, malformed)
    for patch in ({"split": "selection"}, {"family_id": "anchor"}):
        with pytest.raises(ValueError):
            review_change(old, [valid[0].model_copy(update=patch), *valid[1:]], a, a)


def test_sequential_decisions_do_not_use_future_or_held_queries():
    old, valid, a = panel()
    b = {**a, "0": ["a", "c"], "2": ["a", "c"]}
    c = {**b, "4": ["c"], "5": ["a", "c"], "8": ["a", "c"]}
    d = {**b, "5": ["a", "c"], "8": ["a", "c"]}
    blocks = {k: dict(rankings=v) for k, v in zip("abcd", (a, b, c, d), strict=True)}
    lock = [dict(sha=k, g=g, arm="current", seed=11) for g, k in enumerate("abcd")]
    choices, proofs = select(lock, "a", old, valid, blocks)
    assert [r["selected"] for r in choices] == list("abbd")
    assert proofs[choices[2]["review"]] == asdict(review_change(old, valid, b, c))
    held = [t for t in valid if t.family_id != "2"]
    choices, _ = select(lock[:3], "a", old, held, blocks)
    assert choices[2]["selected"] == "b"
    c["6"] = ["a", "c"]
    assert select(lock[:3], "a", old, held, blocks)[0][2]["selected"] == "c"
    assert select(lock[:3], "a", old, valid, blocks)[0][2]["selected"] == "b"


def test_real_historical_repair_and_rollbacks():
    from scripts.p14b_eval import evaluate
    from scripts.run_families import PREVIOUS, previous_protocol, variants
    from scripts.run_product_search import challenge

    dev, old, pins = previous_protocol(PREVIOUS / "proof")
    validation, _ = challenge(dev, pins, queries=PREVIOUS / "queries.json")
    policies = variants(old)
    scores = {}
    for name in ("base", "p6", "ties", "context"):
        scores[name] = evaluate(
            policies[name], dev.tasks + validation, dev.fixture_dir, feedback=False
        )[0]["rankings"]
    prior = review_change(dev.tasks, validation, scores["base"], scores["p6"])
    assert "lost_group" in prior.reasons and len(prior.violations["lost_group"]) == 2
    assert review_change(dev.tasks, validation, scores["base"], scores["ties"]).accepted
    focused = review_change(dev.tasks, validation, scores["ties"], scores["context"])
    assert not focused.accepted and not focused.violations
    assert sum(focused.family_net.values()) == 1
    assert (
        evaluate(policies["base"], dev.tasks + validation, dev.fixture_dir, feedback=False)[0][
            "rankings"
        ]
        == scores["base"]
    )


def test_rank_slot_g3_respects_native_order_and_width():
    from scripts.product_worker import transfer_slate

    actions = ["a", "b", "c"]
    legal = [*actions, "intent-ranking"]
    assert transfer_slate(3, actions, legal) == ["intent-ranking", "a", "b"]
    assert transfer_slate(3, ["a", "intent-ranking", "c"], legal) == ["intent-ranking", "a", "c"]
    assert transfer_slate(4, actions, legal) == actions


def test_malformed_locks_cannot_bypass_review():
    old, valid, before = panel()
    blocks = {"a": dict(rankings=before), "b": dict(rankings=before)}
    start = dict(sha="a", g=0, arm="current", seed=11)
    for lock in (
        [],
        [start, start],
        [start, dict(start, g=2)],
        [start, dict(start, seed=12, sha="b")],
        [start, dict(start, g=1, sha="missing")],
    ):
        with pytest.raises(ValueError):
            select(lock, "a", old, valid, blocks)


def test_ranking_proposal_appears_only_from_third_generation(monkeypatch, harness):
    from scripts.family_lab import FamilyLab
    from scripts.transfer_lab import TransferLab

    monkeypatch.setattr(TransferLab, "options", lambda self, parent: {})
    lab = object.__new__(FamilyLab)
    lab.ranking = "coverage"
    lab.harnesses = {"a": harness}
    lab.seen = set()
    for arm in ("fixed", "current", "adaptive", "gear"):
        lab.engine = arm
        for g in range(1, 6):
            lab.champions = ["a"] * g
            assert ("intent-ranking" in lab.options("a")) == (arm != "fixed" and g >= 3)


def test_held_family_cannot_change_its_own_choice_or_be_split():
    from scripts.family_selection import gate
    from scripts.run_p14b import digest

    old, valid, before = panel()
    old[0] = old[0].model_copy(update={"relevant_groups": [["a", "b"], ["d"]]})
    for t in valid:
        t.relevant_groups[1].append("alt-" + t.family_id)
    products = {"a", "b", "c", "d"} | {"alt-" + t.family_id for t in valid}
    lock = [dict(sha="new" if g else "base", g=g, arm="current", seed=11) for g in range(6)]
    after = {**before, "2": ["a", "c"], "4": ["a", "c"]}

    def block(sha, rankings):
        return dict(
            sha=sha,
            rankings=rankings,
            rankings_sha256=digest(rankings),
            forbidden_hits=0,
            scores={k: int(len(v) == 2) for k, v in rankings.items()},
        )

    def pick(outputs):
        return gate(
            lock, "base", old, valid, [block("base", before), block("new", outputs)], products
        )

    original = pick(after)
    changed = pick({**after, "0": ["c"]})
    held = changed["folds"]["0"]
    for result in (original, changed):
        row = next(r for r in result["held"] if r["fold"] == held)
        assert row["selected"] == "new" and row["size"] == 2
    assert original["decisions"][-1]["selected"] == "new"
    assert changed["decisions"][-1]["selected"] == "base"
    valid[0] = valid[0].model_copy(update={"split": "selection"})
    with pytest.raises(ValueError, match="DEV"):
        gate([lock[0]], "base", old, valid, [block("base", before)], products)
