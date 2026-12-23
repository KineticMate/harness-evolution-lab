"""The tau-bench and dbt numbers in the README must match the archived task results."""

import json
from pathlib import Path

from hel.evaluation.statistics import cluster_bootstrap_ci

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "docs/research"
P48 = "p48-tau-bench-sota/cache_test_"
ARMS = {
    "DSPy GEPA, prompt only": P48 + "dspy_gepa.json",
    "Fixed repair, no search": P48 + "human_fix.json",
    "HEL, full DEV scoring": P48 + "hel_evolved.json",
    "HEL, coupled minibatch": "p49-coupled-minibatch/cache_test_hel_minibatch.json",
    "DSPy GEPA, prompt and policy": P48 + "dspy_gepa_full.json",
}
BASELINES = [
    P48 + "baseline_r0.json",
    P48 + "baseline_r1.json",
    "p49-minibatch-tau/cache_test_hel_minibatch.json",
]


def _load(name: str) -> dict:
    return json.loads((RESEARCH / name).read_text())


def _pp(value: float) -> str:
    text = f"{abs(100 * value):.1f}"
    return text if text == "0.0" else ("+" if value > 0 else "−") + text


def _paired(candidate: dict, baseline: dict) -> str:
    family, new, old = (
        baseline["per_task_family"],
        candidate["per_task_success"],
        baseline["per_task_success"],
    )
    assert new.keys() == old.keys() == family.keys() and len(family) == 62
    deltas = [(family[t], float(new[t]) - float(old[t])) for t in family]
    fixed, broken = (sum(d == sign for _, d in deltas) for sign in (1, -1))
    low, high = cluster_bootstrap_ci(deltas)
    change = _pp((fixed - broken) / len(deltas))
    return f"{fixed} / {broken} | {change} pp [{_pp(low)}, {_pp(high)}] |"


def test_readme_tau_table_matches_task_results():
    readme = (ROOT / "README.md").read_text()
    lines = readme.splitlines()
    baseline = _load(BASELINES[0])
    for label, name in ARMS.items():
        row = next(line for line in lines if line.startswith(f"| {label} |"))
        arm = _load(name)
        passed = sum(arm["per_task_success"].values())
        assert f"| {passed} | {_paired(arm, baseline)}" in row
    runs = [sum(_load(name)["per_task_success"].values()) for name in BASELINES]
    assert "passed {}, {} and {} of 62".format(*runs) in readme


def test_readme_reports_the_dbt_loss():
    result = _load("p47-roadmap/summary.json")
    arms = result["primary_executor_arms"]
    passed = {name: arm["verified_outputs"] for name, arm in arms.items()}
    assert passed == {"original": 14, "human_repair": 20, "hel_evolved": 14}
    comparison = result["paired_comparisons_primary"]["hel_vs_human_PRIMARY"]
    assert comparison["delta_pp"] == -30.0 and comparison["ci95_pp"] == [-50.0, -10.0]
    readme = (ROOT / "README.md").read_text()
    assert "stayed at the baseline's 14 of 20, **30 pp behind** (paired 95% CI 10 to 50)" in readme
