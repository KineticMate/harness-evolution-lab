import pytest

from hel.studies.routing_archive import Observation, compare, escalate, replay

PASS = Observation(True, "supported", 100, 2, 20)
UNSAFE = Observation(True, "contradicted", 200, 1, 80)
FAIL = Observation(False, "contradicted", 100, 2, 200)


def test_query_only_selection_and_accounting():
    flags = [escalate("Oddaj nadwyżkę"), escalate("Gdzie jest przesyłka?")]
    assert flags == [True, False]
    summary = compare([PASS, PASS], [UNSAFE, PASS], flags)
    arms = summary["arms"]
    assert summary["unnecessary_escalations"] == 1
    assert summary["handoff_rate"] == 0.5
    assert arms["routed"]["model_calls"] == 3
    assert arms["routed"]["usage_usd"] == 0.00003
    assert arms["routed"]["model_p95_ms"] == 77
    assert summary["missed_per_haiku_failure"] is None
    assert summary["verdict"] == "NO_CHANGE"


def test_regression_reverts_to_fixed_arm_and_does_not_count_failure_twice():
    result = compare([FAIL, PASS], [PASS, PASS], [False, True])
    assert result["added_failures_vs_sonnet"] == 1
    assert result["missed_risks"] == 1
    assert result["arms"]["routed"]["business_failure_signals"] == 1
    assert result["rollback"] == "fixed_sonnet_shadow"
    assert result["fallback"] == result["arms"]["fixed_sonnet"]
    assert result["verdict"] == "NO_CHANGE"


def test_unpaired_or_drifted_traffic_rejected(tmp_path):
    with pytest.raises(ValueError):
        compare([PASS, PASS], [PASS], [True])
    with pytest.raises(ValueError):
        compare([PASS], [PASS], [1])
    (tmp_path / "oh-plan.json").write_text("{}")
    with pytest.raises(ValueError, match="traffic"):
        replay(tmp_path)
