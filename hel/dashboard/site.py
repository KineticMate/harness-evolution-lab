"""Build the static dashboard: one HTML file per view, no server, no external assets.

Pages:

* ``index.html``: overview of the store.
* ``experiments.html`` and ``exp/<id>.html``: paired reports with the gate verdict.
* ``evolution.html`` and ``round/<id>.html``: proposals, predictions against observed
  deltas, verdicts and ``NO_CHANGE`` reasons.
* ``releases.html`` and ``registry.html``: sealed holdout aggregates and the audit log.
* ``runs.html`` and ``run/<id>.html``: span tree, tool calls, world writes, checkpoints.
* ``diff/<a>--<b>.html``: two runs side by side, for the pairs experiments reference.
* ``coverage.html``: flow-graph coverage from recorded runs (no agent is executed).
"""

from __future__ import annotations

import shutil
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hel.core.types import (
    CandidateVerdict,
    PairedReport,
    Proposal,
    SelectionDecision,
    Span,
    TaskDelta,
)
from hel.dashboard.business import payment_panel
from hel.dashboard.html import (
    Child,
    Num,
    Safe,
    badge,
    ci,
    delta_bar,
    delta_kind,
    diff_block,
    filter_box,
    join,
    link,
    mult,
    page,
    pp,
    pre,
    rate,
    short,
    table,
    tag,
)
from hel.dashboard.store import RunData, Store
from hel.evaluation.report import hard_failures

MARKER = ".hel-dashboard"


@dataclass(frozen=True)
class Verdict:
    label: str
    kind: str  # good | bad | warn | neutral
    reasons: list[str]
    source: str


@dataclass
class BuildResult:
    out: Path
    pages: int
    runs: int
    diffs: int
    problems: list[str] = field(default_factory=list)


# ====================================================================== site


class Site:
    def __init__(self, store: Store, *, all_runs: bool = False) -> None:
        self.store = store
        self.all_runs = all_runs
        self.files: dict[str, str] = {}
        self.round_of_experiment: dict[str, tuple[str, CandidateVerdict, str]] = {}
        self.dev_by_proposal: dict[tuple[str, str], str] = {}
        self.verdicts: dict[str, Verdict] = {}
        self.run_pages: set[str] = set()
        self.diff_pairs: dict[tuple[str, str], list[tuple[str, TaskDelta]]] = {}
        self.run_context: dict[str, list[tuple[str, TaskDelta, str]]] = defaultdict(list)
        # candidate harness sha -> mechanism of the proposal that produced it
        self.origin: dict[str, str] = {}
        for rnd in store.rounds.values():
            for v in rnd.decision.verdicts:
                proposal = rnd.proposals.get(v.proposal_id)
                if v.candidate_sha and proposal:
                    self.origin.setdefault(v.candidate_sha, proposal.mechanism)

    # -------------------------------------------------------------- links

    def run_href(self, run_id: str | None, depth: int) -> str | None:
        if run_id is None or run_id not in self.run_pages:
            return None
        return f"{'../' * depth}run/{run_id}.html"

    def diff_href(self, a: str, b: str, depth: int) -> str | None:
        if (a, b) not in self.diff_pairs:
            return None
        return f"{'../' * depth}diff/{a}--{b}.html"

    def exp_href(self, experiment_id: str | None, depth: int) -> str | None:
        if experiment_id is None or experiment_id not in self.store.experiments:
            return None
        return f"{'../' * depth}exp/{experiment_id}.html"

    def release_href(self, release_id: str | None, depth: int) -> str | None:
        if not release_id:
            return None
        if not any(r.get("release_id") == release_id for r in self.store.releases):
            return None
        return f"{'../' * depth}releases.html#{release_id}"

    def round_href(self, round_id: str, depth: int) -> str | None:
        if round_id not in self.store.rounds:
            return None
        return f"{'../' * depth}round/{round_id}.html"

    def trace_link(self, trace_id: str, depth: int) -> Safe:
        run_id = self.store.trace_to_run.get(trace_id)
        return link(self.run_href(run_id, depth), tag("code", trace_id))

    def harness(self, sha: str | None) -> Safe:
        origin = self.origin.get(sha or "")
        return join(
            [
                tag("span", self.store.harness_label(sha), title=sha or None),
                tag("span", f" ({origin})", cls="muted") if origin else "",
            ]
        )

    # -------------------------------------------------------------- plan

    def plan(self) -> None:
        """Decide verdicts, which runs get a trace page and which pairs get a diff page."""
        store = self.store
        for rnd in store.rounds.values():
            dataset = rnd.evidence.dataset if rnd.evidence else {}
            for v in rnd.decision.verdicts:
                if v.experiment_id:
                    self.round_of_experiment[v.experiment_id] = (rnd.round_id, v, "selection")
                if v.candidate_sha is None or v.stage == "screened_out":
                    continue
                for exp in store.experiments.values():
                    if (
                        exp.baseline_sha == rnd.decision.champion_sha
                        and exp.candidate_sha == v.candidate_sha
                        and exp.dataset.get("split") == "dev"
                        and all(
                            exp.dataset.get(key) == dataset[key]
                            for key in ("id", "checksum")
                            if key in dataset
                        )
                    ):
                        self.dev_by_proposal[rnd.round_id, v.proposal_id] = exp.experiment_id
                        self.round_of_experiment[exp.experiment_id] = (rnd.round_id, v, "dev")
        cumulative = {
            str(e.get("cumulative_experiment_id")): str(e.get("evolution_id"))
            for e in store.evolutions
            if e.get("cumulative_experiment_id")
        }
        for exp in store.experiments.values():
            self.verdicts[exp.experiment_id] = self._verdict(exp, cumulative)

        referenced: set[str] = set()
        for exp in store.experiments.values():
            for row in exp.per_task:
                referenced.update((row.baseline_run, row.candidate_run))
                changed = row.baseline_success != row.candidate_success
                if not (changed or self.all_runs):
                    continue
                pair = (row.baseline_run, row.candidate_run)
                if pair[0] in store.run_ids and pair[1] in store.run_ids and pair[0] != pair[1]:
                    self.diff_pairs.setdefault(pair, []).append((exp.experiment_id, row))
                self.run_pages.update(r for r in pair if r in store.run_ids)
                self.run_context[row.baseline_run].append((exp.experiment_id, row, "baseline"))
                self.run_context[row.candidate_run].append((exp.experiment_id, row, "candidate"))
        for rnd in store.rounds.values():
            traces: list[str] = []
            if rnd.evidence:
                for cluster in rnd.evidence.clusters:
                    traces += cluster.trace_ids
            for proposal in rnd.proposals.values():
                traces += proposal.evidence_trace_ids
            self.run_pages.update(store.trace_to_run[t] for t in traces if t in store.trace_to_run)
        if self.all_runs:
            self.run_pages = set(store.run_ids)
        else:
            self.run_pages.update(self._standalone_runs(referenced))
        for run_id in list(self.run_pages):
            data = store.run(run_id)
            source = (data.world or {}).get("forked_from", {}) if data else {}
            if isinstance(source, dict) and source.get("run") in store.run_ids:
                self.run_pages.add(str(source["run"]))

        # Finalize links only after validating their target records. Store caches reads.
        self.run_pages = {r for r in self.run_pages if store.run(r) is not None}
        self.diff_pairs = {
            pair: rows
            for pair, rows in self.diff_pairs.items()
            if pair[0] in self.run_pages and pair[1] in self.run_pages
        }

    def _standalone_runs(self, referenced: set[str]) -> set[str]:
        """Runs outside every experiment (single runs, replays, forks); they always get a
        page. A report references only the first repeat of each task, so an unreferenced
        ``fresh`` run with the key of a referenced one is a later repeat, not standalone.
        Only run.json is read here: repeats are never loaded with their spans."""
        store = self.store
        covered: set[tuple[str, str, str]] = set()
        for run_id in referenced:
            key = store.run_key(run_id)
            if key is not None:
                covered.add(key[1:])
        standalone: set[str] = set()
        for run_id in store.run_ids - referenced:
            key = store.run_key(run_id)
            if key is None or key[0] != "fresh" or key[1:] not in covered:
                standalone.add(run_id)
        return standalone

    def _verdict(self, exp: PairedReport, cumulative: dict[str, str]) -> Verdict:
        recorded = self.round_of_experiment.get(exp.experiment_id)
        if recorded:
            round_id, v, stage = recorded
            source = f"recorded in round {round_id}"
            if stage == "dev":
                if v.stage == "dev_smoke":
                    return Verdict("rejected at DEV smoke", "bad", v.reasons, source)
                if v.stage == "static_gate":
                    return Verdict("rejected by static gate", "bad", v.reasons, source)
                return Verdict("passed DEV smoke", "good", [], source)
            rnd = self.store.rounds[round_id]
            if v.eligible and rnd.decision.winner_proposal_id == v.proposal_id:
                return Verdict("WINNER", "good", [], source)
            if v.eligible:
                return Verdict("eligible, not selected", "neutral", [], source)
            if all(r.startswith("needs more evidence") for r in v.reasons) and v.reasons:
                return Verdict("needs more evidence", "warn", v.reasons, source)
            return Verdict("rejected on SELECTION", "bad", v.reasons, source)
        source = "current release_gate.yaml"
        if exp.experiment_id in cumulative:
            source = f"cumulative result of {cumulative[exp.experiment_id]}; current gate"
        try:
            from hel.control.policy import load_gate
            from hel.evolution.selection import constraint_violations, evidence_gaps

            gate = load_gate().selection
        except (OSError, ValueError) as exc:
            return Verdict("no gate policy", "neutral", [f"{type(exc).__name__}"], source)
        violations = constraint_violations(exp, gate)
        if violations:
            return Verdict("REJECTED", "bad", violations, source)
        gaps = evidence_gaps(exp, gate)
        if gaps:
            return Verdict("NEEDS_MORE_EVIDENCE", "warn", gaps, source)
        return Verdict("ELIGIBLE_FOR_RELEASE_CHECK", "good", [], source)

    # -------------------------------------------------------------- render

    def render(self) -> None:
        self.plan()
        self.files["experiments.html"] = self.experiments()
        for exp in self.store.experiments.values():
            self.files[f"exp/{exp.experiment_id}.html"] = self.experiment(exp)
        self.files["evolution.html"] = self.evolution()
        for rnd_id in self.store.rounds:
            self.files[f"round/{rnd_id}.html"] = self.round(rnd_id)
        self.files["lineage.html"] = self.lineage()
        self.files["releases.html"] = self.releases()
        self.files["registry.html"] = self.registry()
        self.files["runs.html"] = self.runs()
        for run_id in sorted(self.run_pages):
            data = self.store.run(run_id)
            if data is not None:
                self.files[f"run/{run_id}.html"] = self.run(data)
        for a, b in sorted(self.diff_pairs):
            left, right = self.store.run(a), self.store.run(b)
            if left is not None and right is not None:
                self.files[f"diff/{a}--{b}.html"] = self.diff(left, right, self.diff_pairs[(a, b)])
        self.files["coverage.html"] = self.coverage()
        self.files["index.html"] = self.index()

    # ================================================================ overview

    def index(self) -> str:
        s = self.store
        stats = [
            ("Experiments", len(s.experiments), "experiments.html"),
            ("Evolution runs", len(s.evolutions), "evolution.html"),
            ("Rounds", len(s.rounds), "evolution.html"),
            ("Releases", len(s.releases), "releases.html"),
            ("Registry events", len(s.registry), "registry.html"),
            ("Recorded runs", len(s.run_ids), "runs.html"),
            ("Trace pages", sum(f.startswith("run/") for f in self.files), "runs.html"),
            ("Diff pages", sum(f.startswith("diff/") for f in self.files), "experiments.html"),
            ("Unreadable artifacts", len(s.problems), "#artifact-problems"),
        ]
        tiles = tag(
            "div",
            [
                tag("a", tag("div", tag("b", n), tag("span", label), cls="stat"), href=href)
                for label, n, href in stats
            ],
            cls="grid",
        )
        latest_status: dict[str, dict[str, Any]] = {}
        # Promotion records CHAMPION only for the new sha, so the replaced champion of
        # the same harness keeps CHAMPION as its last event. Only the latest CHAMPION
        # per harness_id is shown as such; earlier ones are shown as SUPERSEDED.
        champion_of: dict[str, str] = {}
        for event in s.registry:
            sha = str(event.get("harness_sha"))
            latest_status[sha] = event
            if event.get("status") == "CHAMPION":
                champion_of[str(s.manifests.get(sha, {}).get("harness_id") or sha)] = sha
        champions: list[list[Child]] = []
        for sha, e in latest_status.items():
            status = str(e.get("status"))
            if status not in ("CHAMPION", "RELEASE_READY", "ROLLED_BACK"):
                continue
            harness_id = str(s.manifests.get(sha, {}).get("harness_id") or sha)
            if status == "CHAMPION" and champion_of.get(harness_id) != sha:
                champions.append(
                    [self.harness(sha), badge("SUPERSEDED", "neutral"), e.get("at", "")]
                )
            else:
                champions.append([self.harness(sha), badge(status, "good"), e.get("at", "")])
        evo_rows = [self._evolution_row(e) for e in s.evolutions[:5]]
        body = [
            tag("h1", "Harness Evolution Lab"),
            tag(
                "p",
                f"Artifact store: {s.root.name}/. Experiments, evolution rounds, releases and "
                "recorded runs, as files. Nothing on these pages calls an agent or a provider.",
                cls="lead",
            ),
            tiles,
            payment_panel(s),
            tag("h2", "Latest evolution runs"),
            table(["Evolution", "Proposer", "Start", "Final", "Rounds", "Result"], evo_rows)
            if evo_rows
            else tag("p", "No evolution run recorded.", cls="muted"),
            tag("h2", "Release status by harness"),
            table(["Harness", "Latest status", "At"], champions)
            if champions
            else tag("p", "No release decision recorded.", cls="muted"),
            self._problems(),
        ]
        return page("Overview", body, current="index.html")

    def _problems(self) -> Safe:
        if not self.store.problems:
            return tag("p", "No unreadable artifacts.", id="artifact-problems", cls="muted")
        return tag(
            "details",
            tag("summary", f"{len(self.store.problems)} artifacts could not be read"),
            tag("ul", [tag("li", tag("code", p)) for p in self.store.problems[:200]]),
            cls="card",
            id="artifact-problems",
        )

    # ================================================================ experiments

    def experiments(self) -> str:
        exps = sorted(
            self.store.experiments.values(),
            key=lambda e: (e.dataset.get("id", ""), e.dataset.get("split", ""), e.experiment_id),
        )
        rows: list[list[Child]] = []
        for e in exps:
            v = self.verdicts[e.experiment_id]
            rows.append(
                [
                    link(self.exp_href(e.experiment_id, 0), tag("code", e.experiment_id)),
                    f"{e.dataset.get('id')} / {e.dataset.get('split')}",
                    join(
                        [self.harness(e.baseline_sha), Safe(" → "), self.harness(e.candidate_sha)]
                    ),
                    Num(e.n_tasks),
                    Num(e.n_families),
                    Num(e.n_runs_per_task),
                    Num(f"{rate(e.success_baseline)} → {rate(e.success_candidate)}"),
                    Num(tag("span", pp(e.delta_pp), cls=f"t-{delta_kind(e.delta_pp)}")),
                    Num(ci(e.ci95_pp)),
                    Num(mult(e.cost_multiplier)),
                    Num(mult(e.p95_latency_multiplier)),
                    badge(v.label, v.kind),
                ]
            )
        body = [
            tag("h1", "Experiments"),
            tag(
                "p",
                "Paired comparisons on identical tasks (DEV and SELECTION). The interval is a "
                "cluster bootstrap over task families. Sealed holdout results appear only on "
                "the Releases page, as aggregates.",
                cls="lead",
            ),
            filter_box("exp-table", "Filter experiments"),
            table(
                [
                    "Experiment",
                    "Dataset / split",
                    "Baseline → candidate",
                    Num("Tasks"),
                    Num("Families"),
                    Num("Runs/task"),
                    Num("Success"),
                    Num("Delta"),
                    Num("95% CI (pp)"),
                    Num("Cost"),
                    Num("p95 latency"),
                    "Gate verdict",
                ],
                rows,
                id_="exp-table",
            )
            if rows
            else tag("p", "No experiment recorded.", cls="muted"),
        ]
        return page("Experiments", body, current="experiments.html")

    def experiment(self, e: PairedReport) -> str:
        v = self.verdicts[e.experiment_id]
        recorded = self.round_of_experiment.get(e.experiment_id)
        d = e.dataset
        metrics = table(
            ["Metric", Num("Baseline"), Num("Candidate"), Num("Delta")],
            [
                [
                    "Strict success",
                    Num(rate(e.success_baseline)),
                    Num(rate(e.success_candidate)),
                    Num(pp(e.delta_pp)),
                ],
                [
                    "Recall@5",
                    Num(rate(e.recall_baseline)),
                    Num(rate(e.recall_candidate)),
                    Num(f"{e.recall_candidate - e.recall_baseline:+.3f}"),
                ],
                [
                    "MRR@5",
                    Num(rate(e.mrr_baseline)),
                    Num(rate(e.mrr_candidate)),
                    Num(f"{e.mrr_candidate - e.mrr_baseline:+.3f}"),
                ],
                ["Mean cost", Num("1.00×"), Num(mult(e.cost_multiplier)), ""],
                ["p95 latency", Num("1.00×"), Num(mult(e.p95_latency_multiplier)), ""],
            ],
        )
        categories = table(
            ["Category", Num("n"), Num("Baseline"), Num("Candidate"), Num("Delta")],
            [
                [
                    name,
                    Num(c.n),
                    Num(f"{c.success_baseline:.2f}"),
                    Num(f"{c.success_candidate:.2f}"),
                    Num(join([pp(c.delta_pp, 1), delta_bar(c.delta_pp)])),
                ]
                for name, c in e.per_category.items()
            ],
        )
        changed = [
            row
            for row in e.per_task
            if row.baseline_success != row.candidate_success or self.all_runs
        ]
        changed.sort(key=lambda r: (r.candidate_success - r.baseline_success, r.task_id))
        task_rows: list[list[Child]] = []
        row_cls: list[str | None] = []
        for row in changed:
            change = row.candidate_success - row.baseline_success
            task_rows.append(
                [
                    tag("code", row.task_id),
                    row.family_id,
                    join(
                        [row.category, Safe(" "), badge("critical", "warn") if row.critical else ""]
                    ),
                    Num(f"{row.baseline_success:.2f} → {row.candidate_success:.2f}"),
                    Num(f"{row.baseline_cost:.4g} → {row.candidate_cost:.4g}"),
                    link(self.run_href(row.baseline_run, 1), "baseline"),
                    link(self.run_href(row.candidate_run, 1), "candidate"),
                    link(self.diff_href(row.baseline_run, row.candidate_run, 1), "diff"),
                ]
            )
            row_cls.append("differs" if change < 0 else None)
        verdict_card = tag(
            "div",
            tag(
                "p",
                tag("b", "Gate verdict: "),
                badge(v.label, v.kind),
                " ",
                tag("span", f"({v.source})", cls="muted"),
            ),
            tag("ul", [tag("li", r) for r in v.reasons]) if v.reasons else "",
            tag(
                "p",
                "Round: ",
                link(self.round_href(recorded[0], 1), tag("code", recorded[0])),
                f", proposal {recorded[1].proposal_id}",
            )
            if recorded
            else "",
            cls="card",
        )
        body = [
            tag("h1", "Experiment ", tag("code", e.experiment_id)),
            tag(
                "p",
                f"Dataset {d.get('id')} split {d.get('split')} version {d.get('version')} "
                f"(sha256 {str(d.get('checksum', ''))[:12]}). {e.n_tasks} tasks in "
                f"{e.n_families} families, {e.n_runs_per_task} run(s) per task.",
                cls="lead",
            ),
            tag(
                "div",
                [
                    tag(
                        "div",
                        tag("b", self.harness(e.baseline_sha)),
                        tag("span", "baseline"),
                        cls="stat",
                    ),
                    tag(
                        "div",
                        tag("b", self.harness(e.candidate_sha)),
                        tag("span", "candidate"),
                        cls="stat",
                    ),
                    tag("div", tag("b", pp(e.delta_pp)), tag("span", "success delta"), cls="stat"),
                    tag("div", tag("b", ci(e.ci95_pp)), tag("span", "95% CI (pp)"), cls="stat"),
                ],
                cls="grid",
            ),
            verdict_card,
            tag("h2", "Metrics"),
            metrics,
            tag("p", f"95% CI method: {e.ci_method}.", cls="muted"),
            tag(
                "p",
                f"Wins / losses / ties: {e.wins} / {e.losses} / {e.ties}. "
                f"{hard_failures(e)} Critical regressions: {len(e.critical_regressions)}.",
            ),
            tag("ul", [tag("li", tag("code", t)) for t in e.critical_regressions])
            if e.critical_regressions
            else "",
            tag("h2", "Per category"),
            categories,
            tag("h2", "Caveats") if e.warnings else "",
            tag("ul", [tag("li", w) for w in e.warnings]) if e.warnings else "",
            tag("h2", "Tasks whose outcome changed" if not self.all_runs else "All tasks"),
            tag(
                "p",
                f"{len(changed)} of {len(e.per_task)} tasks. Regressions first. "
                + ("" if self.all_runs else "Rebuild with --all-runs to list every task."),
                cls="muted",
            ),
            filter_box("task-table", "Filter tasks"),
            table(
                [
                    "Task",
                    "Family",
                    "Category",
                    Num("Success"),
                    Num("Cost"),
                    "Trace A",
                    "Trace B",
                    "Diff",
                ],
                task_rows,
                id_="task-table",
                row_cls=row_cls,
            ),
        ]
        return page(f"Experiment {e.experiment_id}", body, depth=1, current="experiments.html")

    # ================================================================ evolution

    def _evolution_row(self, e: dict[str, Any]) -> list[Child]:
        rounds = e.get("rounds") or []
        decisions = [str(r.get("decision")) for r in rounds if isinstance(r, dict)]
        changed = e.get("start_sha") != e.get("final_sha")
        return [
            link(
                "evolution.html#" + str(e.get("evolution_id")),
                tag("code", str(e.get("evolution_id"))),
            ),
            str(e.get("proposer", "")),
            self.harness(e.get("start_sha")),
            self.harness(e.get("final_sha")),
            Num(len(rounds)),
            join(
                [
                    badge("INCOMPLETE", "neutral")
                    if e.get("incomplete_reason")
                    else badge(
                        "improved" if changed else "NO_CHANGE", "good" if changed else "neutral"
                    ),
                    Safe(" "),
                    " → ".join(decisions),
                ]
            ),
        ]

    def evolution(self) -> str:
        s = self.store
        in_evolution: set[str] = set()
        sections: list[Child] = []
        for e in s.evolutions:
            rounds = [r for r in e.get("rounds") or [] if isinstance(r, dict)]
            in_evolution.update(str(r.get("round_id")) for r in rounds)
            rows = [self._round_row(str(r.get("round_id"))) for r in rounds]
            cumulative = e.get("cumulative_experiment_id")
            sections.append(
                tag(
                    "section",
                    tag("h2", "Evolution ", tag("code", str(e.get("evolution_id")))),
                    tag(
                        "p",
                        f"Proposer {e.get('proposer')}. ",
                        self.harness(e.get("start_sha")),
                        " → ",
                        self.harness(e.get("final_sha")),
                        ". ",
                        join(
                            [
                                "Cumulative SELECTION result: ",
                                link(
                                    self.exp_href(str(cumulative), 0), tag("code", str(cumulative))
                                ),
                                ".",
                            ]
                        )
                        if cumulative
                        else f"INCOMPLETE. {e['incomplete_reason']}"
                        if e.get("incomplete_reason")
                        else "No change from the starting harness.",
                    ),
                    self._round_table(rows),
                    cls="card",
                    id=str(e.get("evolution_id")),
                )
            )
        orphans = sorted(
            (r for r in s.rounds.values() if r.round_id not in in_evolution),
            key=lambda r: r.mtime,
            reverse=True,
        )
        if orphans:
            sections.append(
                tag(
                    "section",
                    tag("h2", "Rounds outside a recorded evolution run"),
                    self._round_table([self._round_row(r.round_id) for r in orphans]),
                    cls="card",
                )
            )
        body = [
            tag("h1", "Evolution runs and rounds"),
            tag(
                "p",
                "Each round diagnoses DEV failures, proposes declarative changes with a written "
                "prediction, and tests them: static gate, DEV smoke, paired SELECTION.",
                cls="lead",
            ),
            tag("h2", "Prediction calibration"),
            self._calibration(),
            *sections,
        ]
        if not s.evolutions and not s.rounds:
            body.append(tag("p", "No evolution run recorded.", cls="muted"))
        return page("Evolution", body, current="evolution.html")

    def lineage(self) -> str:
        """The read-only route from a selected patch to release and rollout evidence."""
        release_by_candidate = {
            str(release.get("candidate_sha")): release for release in self.store.releases
        }
        selected: list[list[Child]] = []
        comparisons: list[list[Child]] = []
        regressions: list[list[Child]] = []
        for rnd in sorted(self.store.rounds.values(), key=lambda item: item.mtime):
            decision = rnd.decision
            round_href = self.round_href(rnd.round_id, 0)
            if round_href is None:
                continue
            attempts = {attempt.proposal_id: attempt for attempt in rnd.attempts}
            for verdict in decision.verdicts:
                proposal = rnd.proposals.get(verdict.proposal_id)
                if proposal is None:
                    continue
                attempt = attempts.get(verdict.proposal_id)
                for category, delta in attempt.dev_delta_by_category_pp.items() if attempt else []:
                    if delta < 0:
                        regressions.append(
                            [
                                link(round_href, tag("code", rnd.round_id)),
                                link(
                                    round_href + f"#{proposal.proposal_id}",
                                    tag("code", proposal.proposal_id),
                                ),
                                category,
                                Num(join([pp(delta, 1), delta_bar(delta)])),
                            ]
                        )
                if verdict.selection_delta_pp is not None:
                    comparisons.append(
                        [
                            link(round_href, tag("code", rnd.round_id)),
                            link(
                                round_href + f"#{proposal.proposal_id}",
                                proposal.mechanism,
                            ),
                            Num(pp(verdict.selection_delta_pp, 1)),
                            Num(ci(verdict.selection_ci95_pp)),
                            Num(mult(verdict.cost_multiplier)),
                            badge(
                                "winner"
                                if decision.winner_proposal_id == proposal.proposal_id
                                else "eligible"
                                if verdict.eligible
                                else "rejected",
                                "good" if verdict.eligible else "bad",
                            ),
                        ]
                    )
            if not decision.winner_sha:
                continue
            proposal = rnd.proposals.get(decision.winner_proposal_id or "")
            winner_verdict = next(
                (
                    item
                    for item in decision.verdicts
                    if item.proposal_id == decision.winner_proposal_id
                ),
                None,
            )
            release = release_by_candidate.get(decision.winner_sha)
            selected.append(
                [
                    link(round_href, tag("code", rnd.round_id)),
                    self.harness(decision.champion_sha),
                    link(
                        round_href + f"#{decision.winner_proposal_id}",
                        proposal.mechanism if proposal else decision.winner_proposal_id or "–",
                    ),
                    self.harness(decision.winner_sha),
                    self.trace_link(proposal.evidence_trace_ids[0], 0)
                    if proposal and proposal.evidence_trace_ids
                    else "–",
                    Num(pp(winner_verdict.selection_delta_pp if winner_verdict else None, 1)),
                    Num(mult(winner_verdict.cost_multiplier if winner_verdict else None)),
                    link(
                        self.release_href(str(release.get("release_id")) if release else None, 0),
                        badge(str(release.get("status")), self._release_kind(release))
                        if release
                        else "not released",
                    ),
                ]
            )
        comparisons.sort(key=lambda row: str(row[1]))
        body: list[Child] = [
            tag("h1", "Lineage and decision evidence"),
            tag(
                "p",
                "Each row follows a selected proposal from its champion through DEV and "
                "SELECTION evidence to an optional release record. Links open the recorded "
                "diff and replayable trace. This view never creates runs.",
                cls="lead",
            ),
            tag("h2", "Selected changes"),
            table(
                [
                    "Round",
                    "Champion",
                    "Mechanism / diff",
                    "Selected harness",
                    "Evidence trace",
                    Num("SELECTION"),
                    Num("Cost"),
                    "Release / rollout",
                ],
                selected,
            )
            if selected
            else tag("p", "No selected proposal has a complete recorded lineage.", cls="muted"),
            tag("h2", "Quality versus cost on SELECTION"),
            table(
                ["Round", "Mechanism / diff", Num("Delta"), Num("95% CI"), Num("Cost"), "Verdict"],
                comparisons,
            )
            if comparisons
            else tag("p", "No candidate reached paired SELECTION in this store.", cls="muted"),
            tag("h2", "Observed DEV regressions"),
            table(["Round", "Proposal", "Category", Num("DEV delta")], regressions)
            if regressions
            else tag("p", "No recorded per-category DEV regression.", cls="muted"),
        ]
        return page("Lineage", body, current="lineage.html")

    def _round_row(self, round_id: str) -> list[Child]:
        rnd = self.store.rounds.get(round_id)
        if rnd is None:
            return [tag("code", round_id), "–", "–", "–", "missing"]
        d = rnd.decision
        winner = next((v for v in d.verdicts if v.proposal_id == d.winner_proposal_id), None)
        return [
            link(self.round_href(round_id, 0), tag("code", round_id)),
            self.harness(d.champion_sha),
            Num(len(d.verdicts)),
            badge(d.decision, "good" if d.decision == "WINNER" else "neutral"),
            tag(
                "span",
                pp(winner.selection_delta_pp) + f" on SELECTION, CI {ci(winner.selection_ci95_pp)}"
                if winner
                else _no_change_reason(d),
                cls="wide",
            ),
        ]

    def _round_table(self, rows: list[list[Child]]) -> Safe:
        return table(["Round", "Champion", Num("Proposals"), "Decision", "Result / reason"], rows)

    @staticmethod
    def _release_kind(release: dict[str, Any] | None) -> str:
        status = str((release or {}).get("status"))
        return {
            "RELEASE_READY": "warn",
            "CHAMPION": "good",
            "REJECTED_HOLDOUT": "bad",
            "ROLLED_BACK": "warn",
        }.get(status, "neutral")

    def _calibration(self) -> Safe:
        """Predicted delta (before testing) against the observed DEV and SELECTION deltas."""
        points: list[tuple[float, float, str, str]] = []
        for rnd in self.store.rounds.values():
            for v in rnd.decision.verdicts:
                if v.predicted_delta_pp is None:
                    continue
                if v.dev_delta_pp is not None:
                    points.append((v.predicted_delta_pp, v.dev_delta_pp, "dev", v.proposal_id))
                if v.selection_delta_pp is not None:
                    points.append(
                        (v.predicted_delta_pp, v.selection_delta_pp, "sel", v.proposal_id)
                    )
        if not points:
            return tag("p", "No tested prediction recorded.", cls="muted")
        values = [p[0] for p in points] + [p[1] for p in points] + [0.0]
        low, high = min(values) - 2, max(values) + 2
        size, pad = 320, 34

        def scale(value: float) -> float:
            return pad + (value - low) / (high - low) * (size - 2 * pad)

        def y(value: float) -> float:
            return size - scale(value)

        marks: list[Safe] = [
            tag(
                "line",
                x1=f"{scale(low):.1f}",
                y1=f"{y(low):.1f}",
                x2=f"{scale(high):.1f}",
                y2=f"{y(high):.1f}",
                stroke="currentColor",
                stroke_opacity="0.35",
                stroke_dasharray="4 4",
            ),
            tag(
                "line",
                x1=pad,
                x2=size - pad,
                y1=f"{y(0):.1f}",
                y2=f"{y(0):.1f}",
                stroke="currentColor",
                stroke_opacity="0.2",
            ),
            tag(
                "line",
                y1=pad,
                y2=size - pad,
                x1=f"{scale(0):.1f}",
                x2=f"{scale(0):.1f}",
                stroke="currentColor",
                stroke_opacity="0.2",
            ),
            tag("text", "predicted (pp) →", x=size - pad, y=size - 4, text_anchor="end"),
        ]
        ticks = sorted({round(low), 0, round(high)})
        marks += [
            tag("text", f"{t:+d}", x=f"{scale(t):.1f}", y=size - pad + 14, text_anchor="middle")
            for t in ticks
        ]
        marks += [
            tag("text", f"{t:+d}", x=pad - 4, y=f"{y(t) + 4:.1f}", text_anchor="end") for t in ticks
        ]
        marks.append(tag("text", "observed (pp)", x=4, y=pad - 12))
        for predicted, observed, kind, proposal_id in points:
            title = tag(
                "title",
                f"{proposal_id}: predicted {predicted:+.1f} pp, "
                f"{'DEV' if kind == 'dev' else 'SELECTION'} {observed:+.1f} pp",
            )
            if kind == "sel":
                marks.append(
                    tag(
                        "circle",
                        title,
                        cx=f"{scale(predicted):.1f}",
                        cy=f"{y(observed):.1f}",
                        r="5",
                        fill="var(--accent)",
                        fill_opacity="0.8",
                    )
                )
            else:
                marks.append(
                    tag(
                        "rect",
                        title,
                        x=f"{scale(predicted) - 4:.1f}",
                        y=f"{y(observed) - 4:.1f}",
                        width="8",
                        height="8",
                        fill="none",
                        stroke="var(--muted)",
                    )
                )
        svg = tag(
            "svg",
            marks,
            viewBox=f"0 0 {size} {size}",
            width="100%",
            style=f"max-width:{size}px;color:var(--fg)",
            role="img",
            aria_label="Predicted against observed success delta per proposal",
        )
        return tag(
            "div",
            svg,
            tag(
                "p",
                f"{len(points)} observations. Filled circles: SELECTION; open squares: DEV. "
                "The dashed line is a perfect prediction. Hover a point for its proposal.",
                cls="muted",
            ),
            cls="card",
        )

    def round(self, round_id: str) -> str:
        rnd = self.store.rounds[round_id]
        d = rnd.decision
        attempts = {a.proposal_id: a for a in rnd.attempts}
        evidence = rnd.evidence
        head: list[Child] = [
            tag("h1", "Round ", tag("code", round_id)),
            tag("p", "Champion ", self.harness(d.champion_sha), cls="lead"),
            tag(
                "div",
                tag(
                    "p",
                    tag("b", "Decision: "),
                    badge(d.decision, "good" if d.decision == "WINNER" else "neutral"),
                ),
                tag("p", d.rationale),
                cls="card",
            ),
        ]
        head.extend(self._round_audit(rnd))
        if evidence:
            m = evidence.baseline_metrics
            head.append(
                tag(
                    "p",
                    f"Champion on DEV ({evidence.dataset.get('id')}): success "
                    f"{m.get('success', 0):.3f}, Recall@5 {m.get('recall_at_5', 0):.3f} over "
                    f"{int(m.get('n_tasks', 0))} tasks.",
                )
            )
            head += [
                tag("h2", "Failure clusters (DEV)"),
                table(
                    ["Cluster", "Category", Num("Count"), "Severity", "Linked files", "Traces"],
                    [
                        [
                            tag("code", c.cluster_id),
                            c.category,
                            Num(f"{c.count}/{c.sample_size}"),
                            badge(
                                c.severity, "bad" if c.severity in ("high", "critical") else "warn"
                            ),
                            join([tag("code", a) for a in c.linked_artifacts]) or "–",
                            join([[self.trace_link(t, 1), Safe(" ")] for t in c.trace_ids[:5]]),
                        ]
                        for c in evidence.clusters
                    ],
                ),
            ]
        tournament: list[list[Child]] = []
        for v in d.verdicts:
            proposal = rnd.proposals.get(v.proposal_id)
            dev_exp = self.dev_by_proposal.get((round_id, v.proposal_id))
            verdict = (
                badge("WINNER", "good")
                if v.proposal_id == d.winner_proposal_id
                else badge("eligible", "neutral")
                if v.eligible
                else badge("screened out", "neutral")
                if v.stage == "screened_out"
                else badge(f"rejected at {v.stage}", "bad")
            )
            tournament.append(
                [
                    tag("a", tag("code", v.proposal_id), href=f"#{v.proposal_id}"),
                    proposal.mechanism if proposal else "–",
                    Num(pp(v.predicted_delta_pp, 1)),
                    Num(link(self.exp_href(dev_exp, 1), pp(v.dev_delta_pp, 1))),
                    Num(link(self.exp_href(v.experiment_id, 1), pp(v.selection_delta_pp, 1))),
                    Num(ci(v.selection_ci95_pp)),
                    Num(mult(v.cost_multiplier)),
                    verdict,
                    tag("span", "; ".join(v.reasons) or "–", cls="wide"),
                ]
            )
        proposals: list[Child] = []
        for v in d.verdicts:
            p = rnd.proposals.get(v.proposal_id)
            if p is None:
                continue
            a = attempts.get(p.proposal_id)
            proposals.append(
                tag(
                    "section",
                    tag("h3", tag("code", p.proposal_id), f" — {p.mechanism}"),
                    tag(
                        "ul",
                        tag("li", tag("b", "Hypothesis: "), p.hypothesis),
                        tag(
                            "li",
                            tag("b", "Prediction (written before testing): "),
                            _prediction(p),
                        ),
                        tag(
                            "li",
                            tag("b", "Observed: "),
                            f"DEV {pp(v.dev_delta_pp, 1)}, SELECTION {pp(v.selection_delta_pp, 1)} "
                            f"CI {ci(v.selection_ci95_pp)}, cost {mult(v.cost_multiplier)}",
                        ),
                        tag("li", tag("b", "Outcome: "), a.outcome if a else v.stage),
                        tag(
                            "li",
                            tag("b", "Evidence traces: "),
                            join(
                                [
                                    [self.trace_link(t, 1), Safe(" ")]
                                    for t in p.evidence_trace_ids[:8]
                                ]
                            )
                            or "–",
                        ),
                        tag(
                            "li",
                            tag("b", "Edited files: "),
                            join([tag("code", f) for f in p.edits]),
                        ),
                    ),
                    self._dev_breakdown(a) if a else "",
                    tag(
                        "details",
                        tag("summary", "Diff"),
                        diff_block(rnd.diffs.get(p.proposal_id, "")),
                    ),
                    cls="card",
                    id=p.proposal_id,
                )
            )
        body = [
            *head,
            tag("h2", "Tournament"),
            table(
                [
                    "Proposal",
                    "Mechanism",
                    Num("Predicted"),
                    Num("DEV"),
                    Num("SELECTION"),
                    Num("95% CI"),
                    Num("Cost"),
                    "Verdict",
                    "Reasons",
                ],
                tournament,
            ),
            tag("h2", "Proposals"),
            *proposals,
        ]
        return page(f"Round {round_id}", body, depth=1, current="evolution.html")

    def _round_audit(self, rnd: Any) -> list[Child]:
        """Show selection evidence without loading tasks or executing anything."""
        config = rnd.config
        audit = rnd.screening
        if config is None and audit is None:
            return [tag("p", "This older round has no persisted screening audit.", cls="muted")]

        parts: list[Child] = [tag("h2", "Experiment configuration")]
        if config:
            data = config.config
            screen = data.get("screening", {}) if isinstance(data.get("screening"), dict) else {}
            budget = data.get("budget_usd")
            dev = data.get("dev") if isinstance(data.get("dev"), dict) else {}
            selection = data.get("selection") if isinstance(data.get("selection"), dict) else {}
            parts.append(
                tag(
                    "div",
                    tag("p", tag("b", "Configuration: "), tag("code", config.config_sha)),
                    tag(
                        "p",
                        "Proposer ",
                        data.get("proposer", "–"),
                        "; strategy ",
                        screen.get("strategy", "full"),
                        "; finalists ",
                        screen.get("keep", "–"),
                        "; seed ",
                        screen.get("seed", "–"),
                        "; generated candidates ",
                        data.get("count", "–"),
                        "; budget USD ",
                        "unbounded" if budget is None else budget,
                    ),
                    tag(
                        "p",
                        "DEV ",
                        str(dev.get("checksum", "–"))[:12],
                        "; SELECTION ",
                        str(selection.get("checksum", "–"))[:12],
                        "; harness ",
                        str(data.get("champion_sha", "–"))[:12],
                        cls="muted",
                    ),
                    cls="card",
                )
            )
        if audit:
            excluded = [v for v in rnd.decision.verdicts if v.stage == "screened_out"]
            stages: list[list[Child]] = []
            for number, stage in enumerate(audit.stages, 1):
                score = (
                    ", ".join(
                        f"{proposal}: {wins:+d}"
                        for proposal, wins in sorted(stage.net_wins.items())
                    )
                    or "–"
                )
                stages.append(
                    [
                        Num(number),
                        Num(len(stage.task_ids)),
                        tag("code", ", ".join(stage.kept) or "–"),
                        tag("span", score, cls="wide"),
                    ]
                )
            excluded_rows = [
                [
                    tag("a", tag("code", verdict.proposal_id), href=f"#{verdict.proposal_id}"),
                    rnd.proposals.get(verdict.proposal_id).mechanism
                    if rnd.proposals.get(verdict.proposal_id)
                    else "–",
                    "; ".join(verdict.reasons) or "–",
                ]
                for verdict in excluded
            ]
            parts.extend(
                [
                    tag("h2", "DEV screening audit"),
                    tag(
                        "p",
                        f"{len(audit.validated)} validated candidates; "
                        f"{len(audit.kept)} finalists; "
                        f"{audit.candidate_task_pairs} recorded candidate-task evaluations. ",
                        "The full DEV and SELECTION gates still decide the winner.",
                        cls="lead",
                    ),
                    table(["Stage", Num("DEV tasks"), "Kept", "Net strict wins"], stages)
                    if stages
                    else tag(
                        "p",
                        "No partial DEV stage. This strategy shortlisted directly.",
                        cls="muted",
                    ),
                    tag("h3", "Excluded before full DEV"),
                    table(["Proposal", "Mechanism", "Reason"], excluded_rows)
                    if excluded_rows
                    else tag("p", "No valid proposal was excluded by screening.", cls="muted"),
                ]
            )
        return parts

    def _dev_breakdown(self, attempt: Any) -> Safe:
        if not attempt.dev_delta_by_category_pp and not attempt.dev_regressions:
            return Safe("")
        rows = [
            [name, Num(join([pp(delta, 1), delta_bar(delta)]))]
            for name, delta in sorted(attempt.dev_delta_by_category_pp.items())
        ]
        return tag(
            "details",
            tag("summary", "DEV breakdown fed back to the proposer"),
            table(["Category", Num("DEV delta")], rows) if rows else "",
            pre(attempt.dev_regressions) if attempt.dev_regressions else "",
        )

    # ================================================================ releases

    def releases(self) -> str:
        cards: list[Child] = []
        for r in self.store.releases:
            h = r["holdout"]
            status_kind = self._release_kind(r)
            per_category = [
                [
                    name,
                    Num(c.get("n")),
                    Num(f"{c.get('success_baseline') or 0:.2f}"),
                    Num(f"{c.get('success_candidate') or 0:.2f}"),
                    Num(join([pp(c.get("delta_pp"), 1), delta_bar(c.get("delta_pp") or 0.0)])),
                ]
                for name, c in h["per_category"].items()
            ]
            cards.append(
                tag(
                    "section",
                    tag("h2", "Release ", tag("code", str(r.get("release_id")))),
                    tag(
                        "p",
                        badge(str(r.get("status")), status_kind),
                        " ",
                        self.harness(r.get("baseline_sha")),
                        " → ",
                        self.harness(r.get("candidate_sha")),
                        f" on {r.get('dataset_id')}",
                    ),
                    tag(
                        "p",
                        f"Sealed holdout, aggregates only: {h.get('n_tasks')} tasks in "
                        f"{h.get('n_families')} families, {h.get('n_runs_per_task')} run(s) per "
                        f"task. Holdout checks used: {r.get('queries_used')}/"
                        f"{r.get('queries_budget')}.",
                        cls="muted",
                    ),
                    table(
                        ["Metric", Num("Champion"), Num("Challenger"), Num("Delta")],
                        [
                            [
                                "Strict success",
                                Num(rate(h.get("success_baseline"))),
                                Num(rate(h.get("success_candidate"))),
                                Num(pp(h.get("delta_pp"))),
                            ],
                            ["95% CI (pp)", "", "", Num(ci(h.get("ci95_pp")))],
                            [
                                "Recall@5",
                                Num(rate(h.get("recall_baseline"))),
                                Num(rate(h.get("recall_candidate"))),
                                "",
                            ],
                            ["Mean cost", Num("1.00×"), Num(mult(h.get("cost_multiplier"))), ""],
                            [
                                "p95 latency",
                                Num("1.00×"),
                                Num(mult(h.get("p95_latency_multiplier"))),
                                "",
                            ],
                            [
                                "Wins / losses / ties",
                                "",
                                "",
                                Num(f"{h.get('wins')} / {h.get('losses')} / {h.get('ties')}"),
                            ],
                            ["Critical regressions", "", "", Num(h.get("n_critical_regressions"))],
                        ],
                    ),
                    tag(
                        "details",
                        tag("summary", "Per category (aggregates)"),
                        table(
                            [
                                "Category",
                                Num("n"),
                                Num("Champion"),
                                Num("Challenger"),
                                Num("Delta"),
                            ],
                            per_category,
                        ),
                    )
                    if per_category
                    else "",
                    tag("p", tag("b", "Gate: "), "passed" if r.get("passed") else "failed"),
                    tag("ul", [tag("li", reason) for reason in r.get("reasons") or []]),
                    self._review_status(r),
                    self._shadow(r.get("shadow") or []),
                    self._rollback_evidence(r),
                    self._lineage(str(r.get("baseline_sha")), str(r.get("candidate_sha"))),
                    tag("details", tag("summary", "Patch"), diff_block(r.get("patch") or "")),
                    cls="card",
                    id=str(r.get("release_id")),
                )
            )
        body = [
            tag("h1", "Releases"),
            tag(
                "p",
                "Each release ran the sealed holdout once in a separate trusted process. Only "
                "the aggregates it returned are shown: no sealed task ids, queries or traces.",
                cls="lead",
            ),
            *cards,
        ]
        if not cards:
            body.append(tag("p", "No release recorded.", cls="muted"))
        return page("Releases", body, current="releases.html")

    def _review_status(self, release: dict[str, Any]) -> Safe:
        """The dashboard explains state. It cannot approve or roll back a release."""
        status = str(release.get("status"))
        reviewer = release.get("reviewer")
        if status == "REJECTED_HOLDOUT":
            label, kind, message = (
                "human approval unavailable",
                "bad",
                "The sealed holdout gate did not pass.",
            )
        elif status == "ROLLED_BACK":
            label, kind, message = (
                "rolled back",
                "warn",
                "The promoted harness was restored to its previous champion.",
            )
        elif reviewer:
            label, kind, message = (
                "human approval recorded",
                "good",
                f"Approved by {reviewer}.",
            )
        else:
            label, kind, message = (
                "awaiting human approval",
                "warn",
                "The dashboard cannot approve this release.",
            )
        return tag(
            "div",
            tag("h3", "Review status"),
            tag("p", badge(label, kind), " ", message),
            tag(
                "p",
                "Recorded reviewer: ",
                reviewer or "none",
                ". Harness application: ",
                "recorded" if release.get("target") else "not applied",
                cls="muted",
            ),
            cls="card",
        )

    def _shadow(self, checks: list[dict[str, Any]]) -> Safe:
        if not checks:
            return tag(
                "div",
                tag("h3", "Shadow checks"),
                tag("p", "No shadow check recorded.", cls="muted"),
            )
        rows: list[list[Child]] = []
        for c in checks:
            verdict = str(c.get("verdict"))
            counts = c.get("status_counts") or {}
            rows.append(
                [
                    tag("code", str(c.get("shadow_id"))),
                    badge(
                        verdict,
                        "good"
                        if verdict == "PASS"
                        else "warn"
                        if verdict == "NEEDS_MORE_TRAFFIC"
                        else "bad",
                    ),
                    Num(c.get("n_requests")),
                    "; ".join(
                        f"{arm}: " + ", ".join(f"{k} {v}" for k, v in sorted(stats.items()))
                        for arm, stats in sorted(counts.items())
                        if isinstance(stats, dict)
                    )
                    if isinstance(counts, dict)
                    else "–",
                    Num(mult(c.get("cost_multiplier"))),
                    Num(mult(c.get("p95_latency_multiplier"))),
                    "yes" if c.get("rates_judged") else "no",
                    tag("span", "; ".join(map(str, c.get("breaches") or [])) or "–", cls="wide"),
                ]
            )
        return tag(
            "div",
            tag("h3", "Shadow checks"),
            table(
                [
                    "Shadow",
                    "Verdict",
                    Num("Requests"),
                    "Statuses",
                    Num("Cost"),
                    Num("p95"),
                    "Rates judged",
                    "Breaches",
                ],
                rows,
            ),
        )

    def _rollback_evidence(self, release: dict[str, Any]) -> Safe:
        release_id = release.get("release_id")
        events = [
            event
            for event in self.store.registry
            if event.get("release_id") == release_id and event.get("stage") == "shadow"
        ]
        if not events:
            return Safe("")
        rows = [
            [
                event.get("at", "–"),
                badge(
                    str(event.get("status")),
                    "warn" if event.get("status") == "ROLLED_BACK" else "bad",
                ),
                event.get("verdict", "–"),
                tag("code", str(event.get("shadow_id", "–"))),
                tag(
                    "span",
                    str(event.get("reason") or event.get("rollback_error") or "–"),
                    cls="wide",
                ),
            ]
            for event in events
        ]
        return tag(
            "div",
            tag("h3", "Rollback evidence"),
            table(["At", "Registry status", "Shadow verdict", "Shadow", "Reason"], rows),
        )

    def _lineage(self, baseline: str, candidate: str) -> Safe:
        by_winner = {
            r.decision.winner_sha: r for r in self.store.rounds.values() if r.decision.winner_sha
        }
        chain: list[Safe] = []
        sha = candidate
        while sha != baseline and sha in by_winner and len(chain) < 50:
            rnd = by_winner[sha]
            p = rnd.proposals.get(rnd.decision.winner_proposal_id or "")
            chain.insert(
                0,
                tag(
                    "li",
                    link(self.round_href(rnd.round_id, 0), tag("code", rnd.round_id)),
                    f": {p.mechanism if p else rnd.decision.winner_proposal_id}",
                ),
            )
            sha = rnd.decision.champion_sha
        if not chain:
            return Safe("")
        return tag("div", tag("b", "Selection lineage:"), tag("ol", chain))

    def registry(self) -> str:
        rows: list[list[Child]] = []
        kinds = {
            "SELECTED": "good",
            "RELEASE_READY": "good",
            "CHAMPION": "good",
            "REJECTED": "bad",
            "ROLLED_BACK": "warn",
        }
        for event in reversed(self.store.registry):
            status = str(event.get("status"))
            extra = {k: v for k, v in event.items() if k not in ("at", "harness_sha", "status")}
            rows.append(
                [
                    tag("span", str(event.get("at", "")), cls="muted nowrap"),
                    self.harness(event.get("harness_sha")),
                    badge(status, kinds.get(status, "neutral")),
                    tag("span", "; ".join(f"{k}: {v}" for k, v in extra.items()), cls="wide"),
                ]
            )
        body = [
            tag("h1", "Registry audit log"),
            tag("p", "Append-only harness status transitions, newest first.", cls="lead"),
            filter_box("registry-table", "Filter by sha, status or reason"),
            table(["At (UTC)", "Harness", "Status", "Details"], rows, id_="registry-table"),
        ]
        return page("Registry", body, current="registry.html")

    # ================================================================ runs

    def runs(self) -> str:
        rows: list[list[Child]] = []
        for run_id in sorted(self.run_pages):
            data = self.store.run(run_id)
            if data is None:
                continue
            r = data.run
            rows.append(
                [
                    link(self.run_href(run_id, 0), tag("code", run_id)),
                    tag("code", r.task_id),
                    data.fixture_id or "–",
                    r.mode,
                    badge(r.status, "good" if r.status == "ok" else "bad"),
                    self.harness(r.harness_sha),
                    Num(r.tool_calls),
                    Num(f"{r.cost_units:.4g}"),
                    Num(len(data.world.get("events", [])) if data.world else "–"),
                ]
            )
        hidden = len(self.store.run_ids) - len(rows)
        body = [
            tag("h1", "Run traces"),
            tag(
                "p",
                f"{len(rows)} of {len(self.store.run_ids)} recorded runs have a page: runs "
                "whose outcome changed in an experiment, runs cited as evidence, and runs "
                "outside every experiment (single runs, replays, forks)."
                + (f" Rebuild with --all-runs to render the other {hidden}." if hidden else ""),
                cls="lead",
            ),
            filter_box("runs-table", "Filter by run, task, mode or harness"),
            table(
                [
                    "Run",
                    "Task",
                    "Dataset",
                    "Mode",
                    "Status",
                    "Harness",
                    Num("Tool calls"),
                    Num("Cost"),
                    Num("World writes"),
                ],
                rows,
                id_="runs-table",
            ),
        ]
        return page("Runs", body, current="runs.html")

    def _span_tree(self, spans: list[Span]) -> Safe:
        children: dict[str | None, list[Span]] = defaultdict(list)
        ids = {s.span_id for s in spans}
        for span in sorted(spans, key=lambda s: s.seq):
            parent = span.parent_span_id if span.parent_span_id in ids else None
            children[parent].append(span)

        def render(span: Span, depth: int) -> Safe:
            head = tag(
                "span",
                tag("b", span.operation),
                tag("code", span.tool_name) if span.tool_name else "",
                tag("span", f"#{span.seq} {span.span_id}", cls="muted"),
                tag("span", f"{span.duration_ms:.1f} ms · {span.cost_units:.4g} u", cls="muted"),
                badge(span.error_type, "bad") if span.error_type else "",
                cls="span-head",
            )
            payload: list[Child] = []
            if span.input is not None:
                payload.append(
                    tag("div", tag("span", "input", cls="muted"), pre(_display_payload(span.input)))
                )
            if span.output is not None:
                payload.append(
                    tag(
                        "div",
                        tag("span", "output", cls="muted"),
                        pre(_display_payload(span.output)),
                    )
                )
            nested = children.get(span.span_id, [])
            return tag(
                "li",
                tag(
                    "details",
                    tag("summary", head),
                    tag("div", payload, cls="cols") if payload else "",
                    open=span.operation == "tool.call" or depth == 0 or None,
                ),
                tag("ul", [render(c, depth + 1) for c in nested]) if nested and depth < 40 else "",
            )

        roots = children.get(None, [])
        if not roots:
            return tag("p", "No spans recorded.", cls="muted")
        return tag("ul", [render(s, 0) for s in roots], cls="tree")

    def _world(self, world: dict[str, Any], depth: int) -> Safe:
        events = [e for e in world.get("events") or [] if isinstance(e, dict)]
        event_rows = [
            [
                Num(e.get("seq")),
                tag("code", e.get("operation")),
                f"{e.get('table')}/record",
                _changes(e.get("before"), e.get("after")),
            ]
            for e in events
        ]
        checkpoints = [c for c in world.get("checkpoints") or [] if isinstance(c, dict)]
        cp_rows: list[list[Child]] = []
        previous = world.get("initial") or {}
        for cp in checkpoints:
            state = cp.get("state") or {}
            cp_rows.append(
                [
                    Num(cp.get("seq")),
                    Num(cp.get("events")),
                    _state_changes(previous, state) if cp.get("seq") else "initial state",
                ]
            )
            previous = state
        fork = world.get("forked_from")
        return tag(
            "section",
            tag("h2", "Simulated world"),
            tag(
                "p",
                "Forked from ",
                link(self.run_href(str(fork.get("run")), depth), tag("code", str(fork.get("run")))),
                f" after call {fork.get('at')}: the first {fork.get('at')} calls were replayed "
                "from its cassette and the world restored from its checkpoint.",
                cls="card",
            )
            if isinstance(fork, dict)
            else "",
            tag("h3", f"Writes ({len(events)})"),
            table([Num("Seq"), "Operation", "Record", "Change"], event_rows)
            if event_rows
            else tag("p", "No write.", cls="muted"),
            tag("h3", f"Checkpoints ({len(checkpoints)})"),
            tag(
                "p",
                "State after each tool call, as changes from the previous checkpoint.",
                cls="muted",
            ),
            table([Num("After call"), Num("Writes so far"), "Changed records"], cp_rows),
            tag(
                "div",
                tag(
                    "details",
                    tag("summary", "Initial state summary"),
                    pre(_state_summary(world.get("initial"))),
                ),
                tag(
                    "details",
                    tag("summary", "Final state summary"),
                    pre(_state_summary(world.get("final"))),
                ),
                cls="cols",
            ),
        )

    def run(self, data: RunData) -> str:
        r = data.run
        contexts = self.run_context.get(r.run_id, [])
        context_rows = [
            [
                link(self.exp_href(exp_id, 1), tag("code", exp_id)),
                side,
                Num(f"{row.baseline_success:.2f} → {row.candidate_success:.2f}"),
                link(self.diff_href(row.baseline_run, row.candidate_run, 1), "diff"),
            ]
            for exp_id, row, side in contexts
        ]
        facts = table(
            ["Field", "Value"],
            [
                ["Run", tag("code", r.run_id)],
                ["Trace", tag("code", r.trace_id)],
                ["Task", tag("code", r.task_id)],
                ["Dataset", data.fixture_id or "–"],
                ["Harness", self.harness(r.harness_sha)],
                ["Fixture", tag("code", short(r.fixture_sha))],
                ["Mode", r.mode],
                ["Status", badge(r.status, "good" if r.status == "ok" else "bad")],
                ["Error", _redacted_text(r.error) if r.error else "–"],
                [
                    "Tool calls",
                    f"{r.tool_calls} ({r.live_tool_calls} live)",
                ],
                ["Cost", f"{r.cost_units:.6g} units"],
                ["Latency", f"{r.latency_ms:.1f} ms"],
            ],
        )
        body = [
            tag("h1", "Run ", tag("code", r.run_id)),
            facts,
            tag("h2", "Output summary"),
            pre(_display_payload(r.output.model_dump()))
            if r.output
            else tag("p", "No output.", cls="muted"),
            tag("h2", "Experiments that used this run") if context_rows else "",
            table(["Experiment", "Side", Num("Success"), "Diff"], context_rows)
            if context_rows
            else "",
            tag("h2", f"Span tree ({len(data.spans)} spans)"),
            tag(
                "p",
                "Payloads are structurally summarized here. Text, model replies and record values "
                "are redacted in this view.",
                cls="muted",
            ),
            self._span_tree(data.spans),
            self._world(data.world, 1) if data.world else "",
        ]
        return page(f"Run {r.run_id}", body, depth=1, current="runs.html")

    def diff(self, a: RunData, b: RunData, contexts: list[tuple[str, TaskDelta]]) -> str:
        ra, rb = a.run, b.run

        def same(x: Any, y: Any) -> str | None:
            return None if x == y else "differs"

        facts_rows: list[list[Child]] = [
            [
                "Run",
                link(self.run_href(ra.run_id, 1), tag("code", ra.run_id)),
                link(self.run_href(rb.run_id, 1), tag("code", rb.run_id)),
            ],
            ["Harness", self.harness(ra.harness_sha), self.harness(rb.harness_sha)],
            ["Task", tag("code", ra.task_id), tag("code", rb.task_id)],
            ["Status", ra.status, rb.status],
            ["Tool calls", Num(ra.tool_calls), Num(rb.tool_calls)],
            ["Cost", Num(f"{ra.cost_units:.4g}"), Num(f"{rb.cost_units:.4g}")],
            ["Latency (ms)", Num(f"{ra.latency_ms:.1f}"), Num(f"{rb.latency_ms:.1f}")],
            [
                "Error",
                _redacted_text(ra.error) if ra.error else "–",
                _redacted_text(rb.error) if rb.error else "–",
            ],
        ]
        facts_cls = [
            None,
            None,
            None,
            same(ra.status, rb.status),
            same(ra.tool_calls, rb.tool_calls),
            same(ra.cost_units, rb.cost_units),
            same(ra.latency_ms, rb.latency_ms),
            same(ra.error, rb.error),
        ]
        for exp_id, row in contexts:
            facts_rows.append(
                [
                    join(["Success in ", link(self.exp_href(exp_id, 1), tag("code", exp_id))]),
                    Num(f"{row.baseline_success:.2f}"),
                    Num(f"{row.candidate_success:.2f}"),
                ]
            )
            facts_cls.append(same(row.baseline_success, row.candidate_success))
        results_a = ra.output.results if ra.output else []
        results_b = rb.output.results if rb.output else []
        result_rows: list[list[Child]] = []
        result_cls: list[str | None] = []
        for i in range(max(len(results_a), len(results_b))):
            left = results_a[i] if i < len(results_a) else None
            right = results_b[i] if i < len(results_b) else None
            result_rows.append(
                [
                    Num(i + 1),
                    "returned" if left is not None else "–",
                    "returned" if right is not None else "–",
                ]
            )
            result_cls.append(same(left, right))
        calls_a = [s for s in a.spans if s.operation == "tool.call"]
        calls_b = [s for s in b.spans if s.operation == "tool.call"]
        call_rows: list[list[Child]] = []
        call_cls: list[str | None] = []
        for i in range(max(len(calls_a), len(calls_b))):
            left_span = calls_a[i] if i < len(calls_a) else None
            right_span = calls_b[i] if i < len(calls_b) else None
            call_rows.append([Num(i + 1), _call_cell(left_span), _call_cell(right_span)])
            call_cls.append(
                same(
                    (left_span.input, left_span.output) if left_span else None,
                    (right_span.input, right_span.output) if right_span else None,
                )
            )
        body: list[Child] = [
            tag("h1", "Run diff"),
            tag(
                "p",
                "A is the baseline, B the candidate. Highlighted rows differ.",
                cls="lead",
            ),
            table(["", "A", "B"], facts_rows, row_cls=facts_cls),
            tag("h2", "Returned results"),
            table([Num("#"), "A", "B"], result_rows, row_cls=result_cls)
            if result_rows
            else tag("p", "Neither run returned results.", cls="muted"),
            tag("h2", "Tool calls in order"),
            table([Num("#"), "A", "B"], call_rows, row_cls=call_cls)
            if call_rows
            else tag("p", "No tool call.", cls="muted"),
        ]
        if a.world or b.world:
            events_a = (a.world or {}).get("events") or []
            events_b = (b.world or {}).get("events") or []
            event_rows: list[list[Child]] = []
            event_cls: list[str | None] = []
            for i in range(max(len(events_a), len(events_b))):
                ea = events_a[i] if i < len(events_a) else None
                eb = events_b[i] if i < len(events_b) else None
                event_rows.append([Num(i + 1), _event_cell(ea), _event_cell(eb)])
                event_cls.append(same(ea, eb))
            final_a = (a.world or {}).get("final") or {}
            final_b = (b.world or {}).get("final") or {}
            body += [
                tag("h2", "World writes"),
                table([Num("#"), "A", "B"], event_rows, row_cls=event_cls)
                if event_rows
                else tag("p", "Neither run wrote anything.", cls="muted"),
                tag("h2", "Final state: records that differ (A → B)"),
                _state_changes(final_a, final_b),
            ]
        body += [
            tag("h2", "Output summaries"),
            tag(
                "div",
                tag(
                    "div",
                    tag("h3", "A"),
                    pre(_display_payload(ra.output.model_dump()) if ra.output else None),
                ),
                tag(
                    "div",
                    tag("h3", "B"),
                    pre(_display_payload(rb.output.model_dump()) if rb.output else None),
                ),
                cls="cols",
            ),
        ]
        return page(f"Diff {ra.run_id} vs {rb.run_id}", body, depth=1, current="experiments.html")

    # ================================================================ coverage

    def coverage(self) -> str:
        from hel.core.adapter import get_adapter
        from hel.twin.flow import coverage, path_of

        combos: dict[tuple[str, str, str], dict[str, str]] = defaultdict(dict)
        categories: dict[str, str] = {}
        for exp in self.store.experiments.values():
            dataset_id = str(exp.dataset.get("id"))
            split = str(exp.dataset.get("split"))
            for row in exp.per_task:
                categories[row.task_id] = row.category
                combos[(exp.baseline_sha, dataset_id, split)].setdefault(
                    row.task_id, row.baseline_run
                )
                combos[(exp.candidate_sha, dataset_id, split)].setdefault(
                    row.task_id, row.candidate_run
                )
        summary: list[list[Child]] = []
        details: list[Child] = []
        for (sha, dataset_id, split), runs in sorted(
            combos.items(), key=lambda kv: (kv[0][1], kv[0][2], self.store.harness_label(kv[0][0]))
        ):
            adapter_id = self.store.adapter_of(sha)
            if adapter_id is None:
                continue
            try:
                graph_fn = getattr(get_adapter(adapter_id), "flow_graph", None)
            except KeyError:
                continue
            if graph_fn is None:
                continue
            paths: dict[str, list[str]] = {}
            for task_id, run_id in runs.items():
                data = self.store.run(run_id)
                if data is not None:
                    paths[task_id] = path_of(data.run, data.spans)
            if not paths:
                continue
            report = coverage(graph_fn(), paths)
            anchor = f"cov-{sha[:12]}-{dataset_id}-{split}"
            summary.append(
                [
                    tag("a", self.harness(sha), href=f"#{anchor}"),
                    f"{dataset_id} / {split}",
                    Num(len(paths)),
                    Num(f"{report.nodes_visited}/{report.nodes_total}"),
                    Num(
                        f"{report.edges_visited}/{report.edges_total} ({report.edge_coverage:.0%})"
                    ),
                    Num(len(report.untested_edges)),
                    Num(
                        badge(str(len(report.unexpected_edges)), "bad")
                        if report.unexpected_edges
                        else "0"
                    ),
                ]
            )
            counts = report.edge_counts
            graph = graph_fn()
            peak = max(counts.values(), default=1)
            edge_rows: list[list[Child]] = []
            edge_cls: list[str | None] = []
            for src, dst in graph.edges:
                key = f"{src} -> {dst}"
                n = counts.get(key, 0)
                edge_rows.append(
                    [
                        tag("code", key),
                        Num(n),
                        tag(
                            "span",
                            tag("span", cls="bar-pos", style=f"left:0;width:{100 * n / peak:.0f}%"),
                            cls="bar",
                        )
                        if n
                        else badge("untested", "warn"),
                    ]
                )
                edge_cls.append(None)
            for src, dst in report.unexpected_edges:
                key = f"{src} -> {dst}"
                edge_rows.append(
                    [tag("code", key), Num(counts.get(key, 0)), badge("not in graph", "bad")]
                )
                edge_cls.append("differs")
            by_category: dict[str, set[str]] = defaultdict(set)
            for task_id, path in paths.items():
                by_category[categories.get(task_id, "?")].add(" → ".join(path))
            details.append(
                tag(
                    "section",
                    tag("h2", self.harness(sha), f" — {dataset_id} / {split}"),
                    table(["Edge", Num("Runs"), "Frequency"], edge_rows, row_cls=edge_cls),
                    tag(
                        "details",
                        tag("summary", "Paths by scenario category"),
                        [
                            tag(
                                "div",
                                tag("h3", category),
                                tag("ul", [tag("li", tag("code", p)) for p in sorted(seen)]),
                            )
                            for category, seen in sorted(by_category.items())
                        ],
                    ),
                    cls="card",
                    id=anchor,
                )
            )
        body = [
            tag("h1", "Flow coverage"),
            tag(
                "p",
                "For adapters that declare a flow graph. Computed from runs already recorded "
                "by experiments; building this page executes no agent. A path is entry → "
                "intent → tool calls → end.",
                cls="lead",
            ),
            table(
                [
                    "Harness",
                    "Dataset / split",
                    Num("Scenarios"),
                    Num("Nodes"),
                    Num("Edges"),
                    Num("Untested"),
                    Num("Unexpected"),
                ],
                summary,
            )
            if summary
            else tag("p", "No recorded experiment uses an adapter with a flow graph.", cls="muted"),
            *details,
        ]
        return page("Flow coverage", body, current="coverage.html")


# ====================================================================== helpers


def _no_change_reason(d: SelectionDecision) -> str:
    """The rationale plus the closest tested candidate and why it was not selected."""
    tested = [v for v in d.verdicts if v.selection_delta_pp is not None]
    if not tested:
        best = max(
            (v for v in d.verdicts if v.dev_delta_pp is not None),
            key=lambda v: v.dev_delta_pp or 0.0,
            default=None,
        )
        if best is None:
            return d.rationale
        return (
            f"{d.rationale}. No candidate reached SELECTION; best on DEV: {best.proposal_id} "
            f"{pp(best.dev_delta_pp, 1)} ({'; '.join(best.reasons)})"
        )
    best = max(tested, key=lambda v: v.selection_delta_pp or 0.0)
    return (
        f"{d.rationale}. Closest: {best.proposal_id} {pp(best.selection_delta_pp, 1)} on "
        f"SELECTION, CI {ci(best.selection_ci95_pp)}: {'; '.join(best.reasons) or 'eligible'}"
    )


def _prediction(p: Proposal) -> str:
    effect = p.predicted_effect
    regressions = "; ".join(effect.possible_regressions) or "none stated"
    return (
        f"{effect.expected_delta_pp:+.1f} pp {effect.metric} by fixing "
        f"{effect.target_failure}; possible regressions: {regressions}"
    )


def _changes(before: Any, after: Any) -> Safe:
    if not isinstance(before, dict) or not isinstance(after, dict):
        return tag("span", "value changed", cls="muted")
    parts = [
        tag("div", tag("code", key), ": value changed")
        for key in sorted(set(before) | set(after))
        if before.get(key) != after.get(key)
    ]
    return join(parts) if parts else tag("span", "no field changed", cls="muted")


def _state_changes(old: Any, new: Any) -> Safe:
    if not isinstance(old, dict) or not isinstance(new, dict):
        return tag("span", "–", cls="muted")
    items: list[Safe] = []
    for table_name in sorted(set(old) | set(new)):
        before = old.get(table_name) or {}
        after = new.get(table_name) or {}
        if not isinstance(before, dict) or not isinstance(after, dict):
            continue
        for record_id in sorted(set(before) | set(after)):
            x, y = before.get(record_id), after.get(record_id)
            if x == y:
                continue
            label = tag("code", f"{table_name}/record")
            if x is None:
                items.append(tag("li", label, " added"))
            elif y is None:
                items.append(tag("li", label, " removed"))
            else:
                items.append(tag("li", label, " ", _changes(x, y)))
    if not items:
        return tag("span", "no change", cls="muted")
    return tag("ul", items)


def _call_cell(span: Span | None) -> Safe:
    if span is None:
        return tag("span", "–", cls="muted")
    args = span.input.get("args") if isinstance(span.input, dict) else span.input
    return join(
        [
            tag("code", span.tool_name or "?"),
            badge(span.error_type, "bad") if span.error_type else "",
            tag(
                "details",
                tag("summary", "redacted args and output"),
                pre(_display_payload({"args": args, "output": span.output})),
            ),
        ]
    )


def _event_cell(event: Any) -> Safe:
    if not isinstance(event, dict):
        return tag("span", "–", cls="muted")
    return join(
        [
            tag("code", f"{event.get('operation')} {event.get('table')}/record"),
            tag("div", _changes(event.get("before"), event.get("after"))),
        ]
    )


def _redacted_text(value: Any) -> str:
    """Keep the existence of an error while withholding its possibly user-supplied text."""
    return "[redacted text]" if value is not None else "–"


def _display_payload(value: Any) -> Any:
    """Preserve trace structure but never serialize prompts, replies, or record values."""
    if isinstance(value, dict):
        # Tool payloads can use a customer identifier as a dictionary key.
        return {"fields_redacted": len(value)}
    if isinstance(value, list | tuple):
        return {"items_redacted": len(value)}
    if isinstance(value, str):
        return "[redacted text]"
    if value is None:
        return None
    return "[redacted value]"


def _state_summary(value: Any) -> dict[str, int | str]:
    if not isinstance(value, dict):
        return {"state": "unavailable"}
    return {
        str(table): len(records) if isinstance(records, dict) else 0
        for table, records in value.items()
    }


# ====================================================================== build


def build(root: Path, out: Path, *, all_runs: bool = False) -> BuildResult:
    """Render the site for the artifact store at ``root`` into ``out``.

    ``out`` is replaced atomically. An existing directory is only replaced if an earlier
    build created it (it carries a marker file), so a mistyped path deletes nothing.
    """
    out = out.resolve()
    if out.exists() and not out.is_dir():
        raise ValueError(f"{out} exists and is not a directory")
    if out.exists() and not (out / MARKER).is_file() and any(out.iterdir()):
        raise ValueError(f"{out} exists and was not created by `hel dashboard build`")
    store = Store.load(root)
    if not store.allowed(out):
        raise ValueError("refusing to write the dashboard inside the sealed directory")
    site = Site(store, all_runs=all_runs)
    site.render()
    out.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".dashboard-", dir=out.parent))
    staging.chmod(0o755)  # mkdtemp creates 0700; the site is meant to be opened and shared
    try:
        for rel, text in site.files.items():
            target = staging / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        (staging / MARKER).write_text("generated by hel dashboard build\n")
        if out.exists():
            shutil.rmtree(out)
        staging.rename(out)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return BuildResult(
        out=out,
        pages=len(site.files),
        runs=sum(1 for rel in site.files if rel.startswith("run/")),
        diffs=sum(1 for rel in site.files if rel.startswith("diff/")),
        problems=store.problems,
    )
