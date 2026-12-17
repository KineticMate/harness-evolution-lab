"""Public agent entry points must work from a checkout without provider access."""

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_agent_paths():
    readme = (ROOT / "README.md").read_text()
    for name in ("llms.txt", "AGENTS.md", "evidence.json"):
        assert f"]({name})" in readme
    for name in ("llms.txt", "AGENTS.md"):
        for target in re.findall(r"\]\(([^)#]+)", (ROOT / name).read_text()):
            assert (ROOT / target).is_file(), target


def test_evidence_matches_public_records():
    subprocess.run([sys.executable, "-I", "scripts/evidence.py", "--check"], cwd=ROOT, check=True)
    data = json.loads((ROOT / "evidence.json").read_bytes())
    for study in ("helpdesk", "bfcl"):
        assert (ROOT / data[study]["protocol"]).is_file()
    assert (ROOT / data["orders"]["source"]["path"]).is_file()
    for item in data["orders"]["sources"].values():
        assert (ROOT / item["path"]).is_file()
    helpdesk = data["helpdesk"]
    assert helpdesk["selected"] in helpdesk["generations"]
    report = subprocess.check_output(
        [sys.executable, "-I", "docs/research/bfcl/check.py"], cwd=ROOT, text=True
    ).splitlines()
    for sample, results in data["bfcl"]["samples"].items():
        for variant in ("baseline", "f21"):
            arm = results[f"{variant}_arm"]
            errors = results["pooled"][f"{variant}_errors"]
            assert f"{sample} {arm} errors {errors}" in report


def test_orders_evidence_keeps_the_ablation_boundary():
    data = json.loads((ROOT / "evidence.json").read_bytes())["orders"]
    policy_only = data["policy_only_pilot"]
    models = {r["display_name"] for r in policy_only["models"]}
    assert len(models) == 3
    assert models == {r["display_name"] for r in data["model_tier_pilot"]["models"]}
    assert all(result["ci_95_pp"][0] == 0.0 for result in policy_only["models"])
    unseen = data["orders_v2_sealed"]["unseen_by_loop"]
    assert unseen["tasks"] == 75 and unseen["families"] == 25
