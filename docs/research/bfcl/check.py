"""Recompute paired results from a minimal, provider-independent grade export."""

import csv
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "grades.csv"
MODELS = ["gpt-6.1-terra", "gpt-6.2-sol"]
ARMS = {
    "A": ["B", "R32", "P32", "F21"],
    "B": ["B", "P", "R", "S", "V", "PR", "PS", "SR", "PSR", "Full", "M"],
}
CATEGORIES = ["simple_python", "multiple", "parallel", "irrelevance"]


def require(condition):
    if not condition:
        raise ValueError("Missing, invalid or duplicated BFCL observation")


def export():
    root = HERE.parents[2] / "artifacts/validation"
    records = []
    for study, folder in [("A", "bfcl-four"), ("B", "bfcl-ablation")]:
        for rep in [1, 2]:
            for path in sorted((root / folder).glob(f"test{rep}*.json")):
                for r in json.loads(path.read_text()):
                    require(r["ok"] == (r["error"] == "ok"))
                    records.append(
                        (
                            study,
                            r["case"],
                            r["category"],
                            r["model"],
                            rep,
                            r["arm"],
                            int(r["ok"]),
                            int(r["retry"]),
                            int(r["error"] == "empty"),
                        )
                    )
    require(len(records) == 6000)
    with DATA.open("w", newline="") as out:
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(
            ["sample", "task", "category", "model", "repeat", "arm", "correct", "retry", "empty"]
        )
        writer.writerows(sorted(records))


def paired(b, c):
    differences = [y - x for x, y in zip(b, c, strict=True)]
    distribution = Counter({0: 1})
    for d in differences:
        next_counts = Counter()
        for x, n in distribution.items():
            next_counts[x + d] += n
            next_counts[x - d] += n
        distribution = next_counts
    return sum(n for x, n in distribution.items() if abs(x) >= abs(sum(differences))) / 2 ** len(b)


def check():
    rows = {}
    tasks = {s: {} for s in ARMS}
    with DATA.open(newline="") as source:
        for r in csv.DictReader(source):
            s, t, c = r["sample"], r["task"], r["category"]
            require(c in CATEGORIES and t.startswith(c + "_") and tasks[s].setdefault(t, c) == c)
            k = s, t, r["model"], r["repeat"], r["arm"]
            require(k not in rows)
            rows[k] = tuple(int(r[name]) for name in ("correct", "retry", "empty"))
            require(all(x in (0, 1) for x in rows[k]))
    require(len(rows) == 6000 and not tasks["A"].keys() & tasks["B"].keys())
    tests = []
    for s, arms in ARMS.items():
        require(Counter(tasks[s].values()) == Counter(dict.fromkeys(CATEGORIES, 25)))
        for m in MODELS:
            scores = {}
            for arm in arms:
                pairs = [[rows[s, t, m, i, arm] for i in ("1", "2")] for t in tasks[s]]
                scores[arm] = [sum(x[0] for x in pair) for pair in pairs]
                print(
                    s,
                    m,
                    arm,
                    sum(scores[arm]),
                    "/200",
                    "retries",
                    sum(x[1] for p in pairs for x in p),
                )
            if s == "B":
                for t in tasks[s]:
                    for i in ("1", "2"):
                        for before, after in [("B", "V"), ("PSR", "Full")]:
                            require(rows[s, t, m, i, before] == rows[s, t, m, i, after])
                            require(rows[s, t, m, i, after][1] == 0)
                for other in ("B", "P", "M"):
                    tests.append((paired(scores[other], scores["Full"]), m, other))
        for a in ["B", "F21" if s == "A" else "Full"]:
            print(s, a, "errors", sum(1 - x[0] for k, x in rows.items() if k[0] == s and k[4] == a))
    adjusted = 0.0
    for i, (p, m, arm) in enumerate(sorted(tests)):
        adjusted = min(1, max(adjusted, (len(tests) - i) * p))
        print("B", m, "Full vs", arm, "Holm p", f"{adjusted:.6g}")


if __name__ == "__main__":
    if sys.argv[1:] == ["--export"]:
        export()
    check()
