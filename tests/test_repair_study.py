"""Campaign checks use the DEV receipt and synthetic blocks, without P5 answers."""

from types import SimpleNamespace

import pytest

from hel.core.util import read_json, write_json
from scripts.product_worker import first_slate
from scripts.run_repair import PROOF, STUDY, admission, direct_effect


def test_common_slate_keeps_native_third_action_and_legacy_behavior():
    native = ["unrelated", "constraint-filter", "third"]
    assert first_slate(native, native) == native
    assert first_slate(native, [*native, "induced-span"]) == [
        "constraint-filter",
        "induced-span",
        "unrelated",
    ]
    with pytest.raises(ValueError, match="control"):
        first_slate(native, ["induced-span"])


def test_tampered_receipt_cannot_enter_optimizers(tmp_path):
    import shutil

    for rel in PROOF:
        (tmp_path / rel).parent.mkdir(exist_ok=True)
        shutil.copyfile(STUDY / "proof" / rel, tmp_path / rel)
    from scripts.repair_discover import training

    dev = training()
    parent, candidate = admission(tmp_path, dev)
    assert parent.sha != candidate.sha
    path = tmp_path / "verification/receipt.json"
    receipt = read_json(path)
    receipt["rollback"]["outputs_match"] = False
    write_json(path, receipt)
    with pytest.raises(ValueError, match="invalid admission"):
        admission(tmp_path, dev)


def test_direct_transfer_vetoes_replaced_forbidden_id_even_with_positive_interval():
    tasks = [SimpleNamespace(id=str(i), family_id=str(i), forbidden=["x", "y"]) for i in range(10)]
    before = dict(
        scores={t.id: 0 for t in tasks}, rankings={t.id: ["x"] for t in tasks}, forbidden_hits=10
    )
    after = dict(
        scores={t.id: 1 for t in tasks}, rankings={t.id: ["ok"] for t in tasks}, forbidden_hits=0
    )
    assert direct_effect(before, after, tasks)["transfer"]
    after["rankings"]["1"] = ["y"]
    after["scores"]["1"] = 0
    after["forbidden_hits"] = 1
    result = direct_effect(before, after, tasks)
    assert result["ci95_pp"][0] > 0 and result["new_forbidden_ids"] == 1
    assert not result["transfer"]


def test_relevance_audit_detects_hidden_regression_on_two_failed_lists():
    from scripts.audit_search_coverage import coverage
    from scripts.run_p14b import digest

    task = SimpleNamespace(
        id="t",
        category="example",
        family_id="one",
        relevant_groups=[["wanted"]],
        forbidden=["prohibited"],
        pass_threshold=1.0,
    )

    def block(ids):
        rankings = {"t": ids}
        return dict(
            rankings=rankings,
            rankings_sha256=digest(rankings),
            scores={"t": 0},
            forbidden_hits=int("prohibited" in ids),
        )

    result = coverage([task], {"wanted", "prohibited"}, block(["wanted", "prohibited"]), block([]))
    assert result["coverage_hold"]
    assert result["lost_relevance"] == result["new_empty"] == ["t"]
    assert not coverage([task], {"prohibited"}, block(["prohibited"]), block(["prohibited"]))[
        "coverage_hold"
    ]
