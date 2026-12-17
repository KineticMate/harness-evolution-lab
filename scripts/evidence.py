"""Summarize two public HEL studies without importing HEL or contacting providers."""

import argparse
import csv
import json
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUMMARY = ROOT / "docs/research/p23/evolution/summary.json"
GRADES = ROOT / "docs/research/bfcl/grades.csv"
OUTPUT = ROOT / "evidence.json"


def source(path):
    return {
        "path": path.relative_to(ROOT).as_posix(),
        "sha256": sha256(path.read_bytes()).hexdigest(),
    }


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Fail if evidence.json is stale")
    mode.add_argument("--write", action="store_true", help="Regenerate evidence.json")
    args = parser.parse_args()
    evidence = {"schema_version": 1, "helpdesk": helpdesk(), "bfcl": bfcl()}
    rendered = json.dumps(evidence, indent=2) + "\n"
    if args.check:
        if not OUTPUT.is_file() or OUTPUT.read_text(encoding="utf-8") != rendered:
            raise SystemExit("evidence.json differs from the records. Review the sources.")
        print("evidence.json matches the archived summary and grades.")
    elif args.write:
        OUTPUT.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
