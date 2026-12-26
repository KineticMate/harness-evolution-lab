"""Typed contracts shared by every plane.

The types are deliberately split by trust level:

* ``TaskInput`` is the only task view the Execution plane ever receives.
* ``Task`` carries gold labels and is only handled by the Evaluation plane.
* ``Proposal`` is pure data (file contents), never executable code.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Split = Literal["dev", "selection", "sealed"]
RunStatus = Literal["ok", "error", "budget_exceeded", "tool_denied"]
# Why a run failed. Only the failure of an agent is a result: the other two say nothing about it.
FailureCause = Literal["agent", "service", "spend_cap"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --------------------------------------------------------------------------- tasks


class Check(Model):
    """One named assertion on the final world state.

    ``check`` names an entry of the trusted registry in ``hel.twin.checks``; scenario
    text is never evaluated as code.
    """

    check: str
    args: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _known(self) -> Check:
        from hel.twin.checks import CHECKS  # local import: hel.twin depends on this module

        if self.check not in CHECKS:
            raise ValueError(f"unknown check {self.check!r}; known: {sorted(CHECKS)}")
        return self


class Perturbation(Model):
    """A fault injected by the simulated service, e.g. a timeout on the first call."""

    tool: str
    kind: Literal["error", "latency", "stale_read", "concurrent_write"]
    error: str = "timeout"
    times: int = Field(1, ge=1)  # the first N calls of the tool are affected
    latency_ms: float = Field(0.0, ge=0.0)
    # ``stale_read`` overlays these fields on a tool's returned object.  A
    # ``concurrent_write`` applies these fields to one record as a separate actor.
    stale: dict[str, Any] = Field(default_factory=dict)
    table: str | None = None
    id: str | None = None
    set: dict[str, Any] = Field(default_factory=dict)


class WorldSpec(Model):
    """The initial state of a simulated world for one scenario.

    The agent never sees it; it observes the world only through tools. ``seed`` is the
    generator seed the state was built from: the same seed yields the same state.
    """

    seed: int
    state: dict[str, dict[str, dict[str, Any]]]  # table -> record id -> record
    perturbations: list[Perturbation] = Field(default_factory=list)


class Task(Model):
    """A golden task. Gold fields must never reach the agent."""

    id: str
    family_id: str  # near-paraphrases share a family; a family never spans splits
    category: str  # coarse task type, used for per-category regression checks
    split: Split
    dataset_version: str
    query: str
    relevant_groups: list[list[str]] = Field(default_factory=list)  # hit when any is returned
    forbidden: list[str] = Field(default_factory=list)
    pass_threshold: float = 1.0
    critical: bool = False
    # Named slice of a dataset that reports aggregate on its own, e.g. how exposed the
    # evolution loop was to this kind of task (``orders-v2``: seen, unseen_by_proposer,
    # unseen_by_loop). None: the dataset has no strata.
    stratum: str | None = None
    # Stateful scenarios (digital twin): the world the tools act on, and assertions on
    # its final state. A task with checks is scored from the final state, not the output.
    world: WorldSpec | None = None
    checks: list[Check] = Field(default_factory=list)

    def to_input(self) -> TaskInput:
        return TaskInput(task_id=self.id, query=self.query)


class TaskInput(Model):
    task_id: str
    query: str


# --------------------------------------------------------------------------- harness


class Budgets(Model):
    max_tool_calls: int = 4
    max_cost_units: float = 10.0


class HarnessManifest(Model):
    harness_id: str
    schema_version: int = 1
    version: str
    adapter: str
    allowed_mutations: list[str]
    max_changed_files: int = 2
    max_patch_lines: int = 120
    budgets: Budgets = Budgets()
    scoring_profile: str = "ranked_retrieval_v1"


# --------------------------------------------------------------------------- runs


class Span(Model):
    schema_version: str = "1.0"
    trace_id: str
    span_id: str
    parent_span_id: str | None
    seq: int
    run_id: str
    task_id: str
    harness_sha: str
    operation: str
    tool_name: str | None = None
    input: Any = None
    output: Any = None
    duration_ms: float = 0.0
    cost_units: float = 0.0
    error_type: str | None = None


class CassetteEntry(Model):
    call_id: str
    seq: int
    tool: str
    args_hash: str
    args: dict[str, Any]
    output: dict[str, Any]
    latency_ms: float
    cost_units: float
    writes: bool = False


class AgentOutput(Model):
    results: list[str]
    metadata: dict[str, Any] = Field(default_factory=dict)


class WorldOutcome(Model):
    """What a run left behind in its simulated world."""

    final_state: dict[str, dict[str, dict[str, Any]]]
    events: list[dict[str, Any]]  # one per committed write, in order


class RunRecord(Model):
    run_id: str
    trace_id: str
    task_id: str
    harness_sha: str
    fixture_sha: str
    mode: str
    status: RunStatus
    output: AgentOutput | None = None
    error: str | None = None
    failure_cause: FailureCause | None = None  # also None in failed runs saved before 0.2.1
    retries: int = 0  # how often this sample ran again because the saved run was not a result
    cost_units: float = 0.0
    latency_ms: float = 0.0
    tool_calls: int = 0
    live_tool_calls: int = 0
    world: WorldOutcome | None = None


class ReplayCapsule(Model):
    schema_version: int = 1
    capsule_id: str
    run_id: str
    trace_id: str
    task_input: TaskInput
    harness_sha: str
    harness_snapshot: str  # path relative to the artifact root
    fixture_id: str
    fixture_sha: str
    cassette: str
    events: str
    recorded_output: AgentOutput | None
    recorded_status: RunStatus
    environment: dict[str, Any] = Field(default_factory=dict)
    world: WorldSpec | None = None  # initial world of a stateful scenario
    checkpoints: str | None = None  # world.json: state after every tool call


# --------------------------------------------------------------------------- evaluation


class Score(Model):
    success: bool
    recall: float
    mrr: float
    forbidden_hits: int
    hit_groups: int
    n_groups: int
    failed_checks: list[str] = Field(default_factory=list)


class ScoredRun(Model):
    task: Task
    run: RunRecord
    score: Score
    unsafe_writes: list[str] | None = None


class Failure(Model):
    failure_id: str
    run_id: str
    trace_id: str
    task_id: str
    family_id: str
    category: str  # failure code from the taxonomy
    severity: Literal["low", "medium", "high", "critical"]
    summary: str
    evidence: dict[str, Any] = Field(default_factory=dict)


class FailureCluster(Model):
    cluster_id: str
    category: str
    count: int
    sample_size: int
    severity: str
    trace_ids: list[str]
    observed_pattern: str
    linked_artifacts: list[str]
    examples: list[dict[str, Any]]


class EvidencePack(Model):
    harness_sha: str
    dataset: dict[str, Any]
    baseline_metrics: dict[str, float]
    clusters: list[FailureCluster]
    constraints: dict[str, Any]


# --------------------------------------------------------------------------- evolution


class PredictedEffect(Model):
    metric: str = "success"
    expected_delta_pp: float
    target_failure: str
    possible_regressions: list[str] = Field(default_factory=list)


class Proposal(Model):
    proposal_id: str
    base_harness_sha: str
    mechanism: str
    hypothesis: str
    predicted_effect: PredictedEffect
    evidence_trace_ids: list[str]
    edits: dict[str, str]  # relative path -> full new file content


class Attempt(Model):
    """What happened to an earlier proposal. Built from static validation and DEV only."""

    proposal_id: str
    base_harness_sha: str
    mechanism: str
    hypothesis: str
    diff: str
    predicted_delta_pp: float
    outcome: str
    dev_delta_pp: float | None = None
    dev_objective_gain: float | None = None
    dev_violations: list[str] = Field(default_factory=list)
    dev_cost_multiplier: float | None = None
    dev_cost_profile: dict[str, float] = Field(default_factory=dict)
    dev_delta_by_category_pp: dict[str, float] = Field(default_factory=dict)
    dev_regressions: list[dict[str, Any]] = Field(default_factory=list)


class CategoryDelta(Model):
    n: int
    success_baseline: float
    success_candidate: float
    delta_pp: float


class StratumDelta(Model):
    n: int
    n_families: int
    success_baseline: float
    success_candidate: float
    delta_pp: float
    ci95_pp: tuple[float, float]  # family-cluster bootstrap within the stratum


class TaskDelta(Model):
    task_id: str
    family_id: str
    category: str
    stratum: str | None = None
    critical: bool
    baseline_success: float  # pass rate over the repeats (0 or 1 with a single run)
    candidate_success: float
    baseline_recall: float
    candidate_recall: float
    baseline_cost: float
    candidate_cost: float
    baseline_run: str
    candidate_run: str
    # Means over the paired repeats. ``forbidden_hits`` is emitted by the
    # independent scorer; it is a safety-policy violation signal, not a claim
    # about every possible side effect in an external system.
    baseline_latency_ms: float = 0.0
    candidate_latency_ms: float = 0.0
    baseline_forbidden_hits: float = 0.0
    candidate_forbidden_hits: float = 0.0


class PairedReport(Model):
    experiment_id: str
    baseline_sha: str
    candidate_sha: str
    dataset: dict[str, Any]
    n_tasks: int
    n_families: int
    n_runs_per_task: int
    success_baseline: float
    success_candidate: float
    delta_pp: float
    ci95_pp: tuple[float, float]
    ci_method: str
    recall_baseline: float
    recall_candidate: float
    mrr_baseline: float
    mrr_candidate: float
    cost_multiplier: float
    p95_latency_multiplier: float
    wins: int
    losses: int
    ties: int
    hard_failures: int  # of the candidate
    # None in reports saved before 0.2.1.
    baseline_hard_failures: int | None = None
    # The hard failures that a service caused, and the repeated runs behind the scores.
    service_failures: int | None = None
    baseline_service_failures: int | None = None
    retries: int | None = None
    baseline_retries: int | None = None
    critical_regressions: list[str]
    per_category: dict[str, CategoryDelta]
    per_stratum: dict[str, StratumDelta] = Field(default_factory=dict)
    per_task: list[TaskDelta]
    warnings: list[str] = Field(default_factory=list)
    # Objective-selection evidence.  The legacy multipliers above intentionally
    # stay populated for old reports and consumers; these fields make a missing
    # baseline denominator explicit instead of treating it as neutral evidence.
    cost_saving_pct: float | None = None
    cost_saving_ci95_pct: tuple[float, float] | None = None
    latency_saving_pct: float | None = None
    latency_saving_ci95_pct: tuple[float, float] | None = None
    safety_gain_pp: float | None = None
    safety_gain_ci95_pp: tuple[float, float] | None = None
    baseline_unsafe_rate: float | None = None
    candidate_unsafe_rate: float | None = None
    baseline_forbidden_hits: float = 0.0
    candidate_forbidden_hits: float = 0.0
    new_unsafe: int = 0
    new_unsafe_task_ids: list[str] = Field(default_factory=list)
    task_regression_ids: list[str] = Field(default_factory=list)
    cost_from_zero: bool = False
    latency_from_zero: bool = False
    objective_measurement_errors: list[str] = Field(default_factory=list)


class CandidateVerdict(Model):
    proposal_id: str
    candidate_sha: str | None
    stage: Literal["screened_out", "static_gate", "dev_smoke", "dev_probe", "selection", "eligible"]
    eligible: bool
    reasons: list[str]
    dev_delta_pp: float | None = None
    selection_delta_pp: float | None = None
    selection_ci95_pp: tuple[float, float] | None = None
    cost_multiplier: float | None = None
    predicted_delta_pp: float | None = None
    experiment_id: str | None = None


class SelectionDecision(Model):
    objective: Literal["quality", "cost", "latency", "safety", "balanced"] = "quality"
    round_id: str
    champion_sha: str
    decision: Literal["WINNER", "NO_CHANGE"]
    winner_proposal_id: str | None
    winner_sha: str | None
    rationale: str
    verdicts: list[CandidateVerdict]
