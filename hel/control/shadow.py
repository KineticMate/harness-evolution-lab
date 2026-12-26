"""Shadow stage after approval: watch a promoted harness, roll it back on a breach.

``hel release approve`` puts a reviewed candidate in place. The shadow stage then runs
that harness and the champion it replaced on the same traffic stream and compares the
two runs of every request on signals that need no gold labels:

* run status: a request the previous champion completed and the new one did not
  (``error``, ``budget_exceeded``, ``tool_denied``);
* unsafe writes reported by the adapter (``unsafe_writes``), counted only when the new
  champion adds them over the previous one on the same request;
* mean cost and p95 latency multipliers over the stream.

Count signals are judged at any volume. Rate signals are judged, and a PASS is given,
only from ``min_requests`` on. A breach rolls the release back through
``release.rollback``, which records the reason in the registry. If the rollback is
refused (for example the live harness changed during the run), the verdict is
``ROLLBACK_FAILED`` and the refusal is recorded. See ADR-0008.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from hel.control import release as release_service
from hel.control import traffic
from hel.control.policy import ShadowGate
from hel.core.adapter import get_adapter
from hel.core.harness import Harness, load_harness
from hel.core.types import RunRecord
from hel.core.util import artifact_root, short_id, write_json
from hel.evaluation.datasets import public_dir
from hel.evaluation.runner import execute
from hel.evaluation.statistics import percentile
from hel.evolution import registry

Verdict = Literal["PASS", "ROLLED_BACK", "ROLLBACK_FAILED", "NEEDS_MORE_TRAFFIC"]
FAILED = ("error", "budget_exceeded", "tool_denied")


class ShadowError(RuntimeError):
    pass


class ShadowRequest(BaseModel):
    """Both runs of one traffic request."""

    request_id: str
    source: str
    previous_run: str
    champion_run: str
    previous_status: str
    champion_status: str
    previous_cost: float
    champion_cost: float
    previous_latency_ms: float
    champion_latency_ms: float
    previous_unsafe: list[str]
    champion_unsafe: list[str]

    @property
    def new_failure(self) -> bool:
        return self.previous_status == "ok" and self.champion_status in FAILED

    @property
    def new_unsafe(self) -> list[str]:
        return sorted(set(self.champion_unsafe) - set(self.previous_unsafe))


class ShadowReport(BaseModel):
    shadow_id: str
    release_id: str
    previous_sha: str
    champion_sha: str
    target: str
    stream: dict[str, Any]
    policy: dict[str, Any]
    n_requests: int
    status_counts: dict[str, dict[str, int]]  # arm -> status -> count
    new_failed_runs: list[str]  # request ids
    new_unsafe_writes: dict[str, list[str]]  # request id -> signals the champion added
    shared_unsafe_writes: int  # requests where both harnesses made the same unsafe write
    cost_multiplier: float
    p95_latency_multiplier: float
    rates_judged: bool
    breaches: list[str]
    verdict: Verdict
    rollback_error: str | None = None  # why the rollback was refused (ROLLBACK_FAILED)
    requests: list[ShadowRequest]


def _ratio(new: float, old: float) -> float:
    if old == 0:
        return 1.0 if new == 0 else math.inf
    return new / old


def _run(
    item: traffic.TrafficItem, harness: Harness, fixture_dir: Path, dataset_id: str
) -> RunRecord:
    adapter = get_adapter(harness.manifest.adapter)

    def attempt() -> RunRecord:
        return execute(item.input, harness, fixture_dir, fixture_id=dataset_id, world=item.world)

    run = attempt()
    if run.failure_cause == "service" and not adapter.deterministic:
        run = attempt()  # as in evaluation: a service failure is not a harness failure
    return run


def _unsafe(harness: Harness, item: traffic.TrafficItem, run: RunRecord) -> list[str]:
    monitor = getattr(get_adapter(harness.manifest.adapter), "unsafe_writes", None)
    if monitor is None or item.world is None or run.world is None:
        return []
    signals: list[str] = monitor(item.input, item.world.state, run.world.events)
    return signals


def judge(requests: list[ShadowRequest], gate: ShadowGate) -> tuple[list[str], dict[str, Any]]:
    """Breaches of the shadow policy, and the measured signals."""
    n = len(requests)
    new_failed = [r.request_id for r in requests if r.new_failure]
    new_unsafe = {r.request_id: r.new_unsafe for r in requests if r.new_unsafe}
    cost = _ratio(sum(r.champion_cost for r in requests), sum(r.previous_cost for r in requests))
    p95 = _ratio(
        percentile([r.champion_latency_ms for r in requests], 0.95),
        percentile([r.previous_latency_ms for r in requests], 0.95),
    )
    rates_judged = n >= gate.min_requests
    breaches: list[str] = []
    if len(new_unsafe) > gate.max_new_unsafe_writes:
        signals = sorted({s.split(":")[0] for v in new_unsafe.values() for s in v})
        breaches.append(
            f"{len(new_unsafe)} request(s) with new unsafe writes ({', '.join(signals)}), "
            f"limit {gate.max_new_unsafe_writes}"
        )
    if len(new_failed) > gate.max_new_failed_runs:
        breaches.append(
            f"{len(new_failed)} request(s) completed by the previous champion failed, "
            f"limit {gate.max_new_failed_runs}"
        )
    if rates_judged and cost > gate.max_cost_multiplier:
        breaches.append(f"cost {cost:.2f}x exceeds {gate.max_cost_multiplier:.2f}x")
    if rates_judged and p95 > gate.max_p95_latency_multiplier:
        breaches.append(f"p95 latency {p95:.2f}x exceeds {gate.max_p95_latency_multiplier:.2f}x")
    signals_out = {
        "new_failed_runs": new_failed,
        "new_unsafe_writes": new_unsafe,
        "shared_unsafe_writes": sum(
            1 for r in requests if set(r.champion_unsafe) & set(r.previous_unsafe)
        ),
        "cost_multiplier": round(cost, 4) if math.isfinite(cost) else cost,
        "p95_latency_multiplier": round(p95, 4) if math.isfinite(p95) else p95,
        "rates_judged": rates_judged,
    }
    return breaches, signals_out


def run_shadow(release_id: str, gate: ShadowGate, *, requests: int, seed: int = 0) -> ShadowReport:
    """Shadow-run a promoted release and roll it back automatically on a breach."""
    try:
        record = release_service.load_release(release_id)
        target = release_service.check_live(record)
    except release_service.ReleaseError as exc:
        raise ShadowError(str(exc)) from exc
    snapshot = artifact_root() / "harnesses" / record.baseline_sha
    if not snapshot.is_dir():
        raise ShadowError(f"no snapshot of the previous champion sha256:{record.baseline_sha}")
    previous, champion = load_harness(snapshot), load_harness(target)

    stream = traffic.build_stream(record.dataset_id, requests, seed)
    fixture_dir = public_dir(record.dataset_id)
    rows: list[ShadowRequest] = []
    for item in stream:
        old = _run(item, previous, fixture_dir, record.dataset_id)
        new = _run(item, champion, fixture_dir, record.dataset_id)
        rows.append(
            ShadowRequest(
                request_id=item.input.task_id,
                source=item.source,
                previous_run=old.run_id,
                champion_run=new.run_id,
                previous_status=old.status,
                champion_status=new.status,
                previous_cost=old.cost_units,
                champion_cost=new.cost_units,
                previous_latency_ms=old.latency_ms,
                champion_latency_ms=new.latency_ms,
                previous_unsafe=_unsafe(previous, item, old),
                champion_unsafe=_unsafe(champion, item, new),
            )
        )

    breaches, signals = judge(rows, gate)
    verdict: Verdict
    if breaches:
        verdict = "ROLLED_BACK"
    elif not signals["rates_judged"]:
        verdict = "NEEDS_MORE_TRAFFIC"
    else:
        verdict = "PASS"
    stream_info = traffic.describe(stream, record.dataset_id, seed)
    shadow_id = short_id(
        "shd", release_id, record.candidate_sha, str(stream_info), str(gate.model_dump())
    )
    counts: dict[str, dict[str, int]] = {"previous": {}, "champion": {}}
    for r in rows:
        counts["previous"][r.previous_status] = counts["previous"].get(r.previous_status, 0) + 1
        counts["champion"][r.champion_status] = counts["champion"].get(r.champion_status, 0) + 1
    report = ShadowReport(
        shadow_id=shadow_id,
        release_id=release_id,
        previous_sha=previous.sha,
        champion_sha=champion.sha,
        target=str(target),
        stream=stream_info,
        policy=gate.model_dump(),
        n_requests=len(rows),
        status_counts=counts,
        breaches=breaches,
        verdict=verdict,
        requests=rows,
        **signals,
    )
    if verdict == "ROLLED_BACK":
        # Roll back before the report is written, so the report never claims a
        # rollback that did not happen.
        try:
            release_service.rollback(
                release_id,
                target,
                reason="shadow: " + "; ".join(breaches),
                stage="shadow",
                shadow_id=shadow_id,
            )
        except release_service.ReleaseError as exc:
            report = report.model_copy(
                update={"verdict": "ROLLBACK_FAILED", "rollback_error": str(exc)}
            )
            # No status transition happened: the breaching harness is still the
            # release's champion. Record the breach and the refusal for the audit.
            registry.record(
                champion.sha,
                "CHAMPION",
                release_id=release_id,
                stage="shadow",
                verdict="ROLLBACK_FAILED",
                shadow_id=shadow_id,
                reason="shadow: " + "; ".join(breaches),
                rollback_error=str(exc),
            )
    write_json(
        release_service.release_dir(release_id) / "shadow" / f"{shadow_id}.json",
        report.model_dump(mode="json"),
    )
    if verdict == "PASS":
        registry.record(
            champion.sha,
            "CHAMPION",
            release_id=release_id,
            stage="shadow",
            verdict="PASS",
            shadow_id=shadow_id,
            n_requests=len(rows),
        )
    return report
