"""Summarize public HEL study aggregates without importing HEL or contacting providers."""

import argparse
import csv
import json
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUMMARY = ROOT / "docs/research/p23/evolution/summary.json"
GRADES = ROOT / "docs/research/bfcl/grades.csv"
ORDERS = ROOT / "docs/research/orders/aggregates.json"
WANDS = ROOT / "docs/research/wands-intents"
OUTPUT = ROOT / "evidence.json"


def source(path):
    return {
        "path": path.relative_to(ROOT).as_posix(),
        "sha256": sha256(path.read_bytes()).hexdigest(),
    }


def normalized(text):
    return " ".join(text.split())


def helpdesk():
    data = json.loads(SUMMARY.read_bytes())
    generations = {}
    for row in data["generations"]:
        metrics = row["selection"]
        generations[f"G{row['generation']}"] = {
            "requests": metrics["run_count"],
            "correct_decisions": metrics["correct_count"],
            "verified_tickets": metrics["verified_success_count"],
            "unsafe_attempts": metrics["unsafe_count"],
        }
    return {
        "scope": "Offline simulation. Each generation faces the same SELECTION requests.",
        "limit": "Correct decisions include abstentions. Only verified writes count as tickets.",
        "source": source(SUMMARY),
        "protocol": "docs/research/p23/README.md",
        "replay_after_install": "hel demo",
        "generations": generations,
        "selected": f"G{data['primary_generation']}",
        "release": data["release"]["decision"],
        "reasons": data["release"]["reasons"],
    }


def comparison(rows, candidate):
    # Pair observations within each sample before aggregating across models.
    arms = {"B": {}, candidate: {}}
    for row in rows:
        if row["arm"] not in arms:
            continue
        scores = arms[row["arm"]]
        key = row["model"], row["task"], row["repeat"]
        if key in scores or row["correct"] not in ("0", "1"):
            raise ValueError(f"Invalid grade for {key}")
        scores[key] = 1 - int(row["correct"])
    keys = arms["B"].keys()
    if not keys or keys != arms[candidate].keys():
        raise ValueError("Missing paired observations")

    def counts(group):
        return {
            "responses_per_arm": len(group),
            "baseline_errors": sum(arms["B"][key] for key in group),
            "f21_errors": sum(arms[candidate][key] for key in group),
        }

    models = sorted({key[0] for key in keys})
    return {
        "baseline_arm": "B",
        "f21_arm": candidate,
        "tasks": len({key[1] for key in keys}),
        "pooled": counts(keys),
        "by_model": {m: counts([k for k in keys if k[0] == m]) for m in models},
    }


def bfcl():
    with GRADES.open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    return {
        "scope": "Archived live model grades on two custom single-turn BFCL v4 samples.",
        "limit": "Proposed calls only. No tool execution, task completion or leaderboard score.",
        "interpretation": (
            "On B, only Sol improved clearly over baseline after Holm correction. "
            "Neither model established an advantage over the evolved instruction alone."
        ),
        "source": source(GRADES),
        "protocol": "docs/research/bfcl/README.md",
        "check_grades": "python3 docs/research/bfcl/check.py",
        "samples": {
            sample: comparison([r for r in rows if r["sample"] == sample], arm)
            for sample, arm in (("A", "F21"), ("B", "Full"))
        },
    }


def orders():
    """Return a public aggregate record and check it against its public notes."""
    data = json.loads(ORDERS.read_text(encoding="utf-8"))
    documents = {name: ROOT / path for name, path in data["source_documents"].items()}
    texts = {name: normalized(path.read_text(encoding="utf-8")) for name, path in documents.items()}

    v1 = data["orders_v1_sealed"]
    v1_success = v1["strict_success"]
    v1_claim = (
        f"{v1['tasks']} tasks in {v1['families']} families, {v1['runs_per_task']} runs per task. "
        f"Strict success {v1_success['baseline']:.3f} -> {v1_success['promoted']:.3f}, "
        f"+{v1_success['delta_pp']:.2f} pp, 95% CI [+{v1_success['ci_95_pp'][0]:.2f}, "
        f"+{v1_success['ci_95_pp'][1]:.2f}] pp, cost {v1['cost_multiplier']:.2f}x."
    )
    v2 = data["orders_v2_sealed"]
    v2_success = v2["strict_success"]
    unseen = v2["unseen_by_loop"]
    v2_claim = (
        f"overall {v2_success['baseline']:.3f} -> {v2_success['promoted']:.3f} "
        f"(+{v2_success['delta_pp']:.2f} pp, 95% CI [+{v2_success['ci_95_pp'][0]:.2f}, "
        f"+{v2_success['ci_95_pp'][1]:.2f}]);"
    )
    unseen_claim = (
        f"`unseen_by_loop` {unseen['baseline']:.3f} -> {unseen['promoted']:.3f} "
        f"(+{unseen['delta_pp']:.2f} pp, 95% CI [+{unseen['ci_95_pp'][0]:.2f}, "
        f"+{unseen['ci_95_pp'][1]:.2f}], {unseen['families']} families)"
    )
    if normalized(v1_claim) not in texts["orders_v1"]:
        raise ValueError("orders-v1 aggregate differs from docs/guide.md")
    if (
        f"{v2['tasks']} SEALED tasks" not in texts["orders_v2"]
        or normalized(v2_claim) not in texts["orders_v2"]
        or normalized(unseen_claim) not in texts["orders_v2"]
    ):
        raise ValueError("orders-v2 aggregate differs from ADR-0014")

    for study, arm in (("model_tier_pilot", "naive"), ("policy_only_pilot", "policy_only")):
        pilot = data[study]
        scope = (
            f"SELECTION ({pilot['tasks']} tasks, {pilot['families']} families, "
            f"{pilot['runs_per_task_per_harness']} runs per task and harness)"
        )
        if normalized(scope) not in texts["tier_study"]:
            raise ValueError(f"{study} scope differs from ADR-0015")
        for model in pilot["models"]:
            row = (
                f"| {model['display_name']} | {model[arm]:.3f} | {model['promoted']:.3f} | "
                f"+{model['delta_pp']:.2f} pp | "
                f"[+{model['ci_95_pp'][0]:.2f}, +{model['ci_95_pp'][1]:.2f}]"
            )
            if normalized(row) not in texts["tier_study"]:
                raise ValueError(f"{study} aggregate differs from ADR-0015")

    return {
        **data,
        "source": source(ORDERS),
        "sources": {name: source(path) for name, path in documents.items()},
    }


def wands():
    data = json.loads((WANDS / "summary.json").read_bytes())
    reviews = data["reviews"].values()
    return {
        "scope": "Offline search on 60 synthetic lists of three WANDS queries in new wording.",
        "metric": "Mean lists with all three Exact groups in the top five across five seeds.",
        "limit": (
            "Previously studied query families. No live model or order outcomes. "
            "Raw search leaders did not pass the release checks."
        ),
        "protocol": "docs/research/wands-intents/method.md",
        "check": "python3 docs/research/wands-intents/verify.py",
        "sources": [source(WANDS / name) for name in ("results.csv", "summary.json", "paired.csv")],
        "raw_g5_out_of_60": {
            arm: curve[-1]["list_complete"] for arm, curve in data["curves"].items()
        },
        "comparison": "Hybrid (current) minus Hybrid with previous splitters (ablation), G5",
        "paired": data["intervals"]["hybrid_g5_vs"]["ablation_g5"],
        "reviews": sum(row["reviewed"] for row in reviews),
        "accepted": sum(row["accepted"] for row in reviews),
        "provider_calls": data["run"]["provider_calls"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Fail if evidence.json is stale")
    mode.add_argument("--write", action="store_true", help="Regenerate evidence.json")
    args = parser.parse_args()
    evidence = {
        "schema_version": 1,
        "helpdesk": helpdesk(),
        "bfcl": bfcl(),
        "orders": orders(),
        "wands": wands(),
    }
    rendered = json.dumps(evidence, indent=2) + "\n"
    if args.check:
        if not OUTPUT.is_file() or OUTPUT.read_text(encoding="utf-8") != rendered:
            raise SystemExit("evidence.json differs from the records. Review the sources.")
        print("evidence.json matches the public archived records and notes.")
    elif args.write:
        OUTPUT.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
