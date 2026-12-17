"""Replay modes with explicit guarantees.

``event_playback``  re-executes the agent against the recorded tool cassette. No
                    tool implementation is called; the output must match the
                    recording. Verifies the trace, not a new harness.
``snapshot_rerun``  runs a (possibly different) harness live against the *same*
                    fixture snapshot, verified by checksum.

``checkpoint_fork`` resumes a recorded run of a stateful scenario after N tool
                    calls with a (possibly different) harness: the first N calls are
                    served from the cassette, the world is restored to its recorded
                    checkpoint after call N, and the rest runs live on that copy. A
                    harness that diverges before the checkpoint fails the fork.
"""

from __future__ import annotations

from dataclasses import dataclass

from hel.core.adapter import get_adapter
from hel.core.harness import Harness, load_harness
from hel.core.types import RunRecord
from hel.core.util import artifact_root
from hel.evaluation.datasets import public_dir
from hel.evaluation.runner import (
    Fork,
    execute,
    load_capsule,
    load_cassette,
    load_spans,
    load_world,
)


class ReplayError(RuntimeError):
    pass


@dataclass(frozen=True)
class PlaybackResult:
    capsule_id: str
    source_run: str
    replay_run: str
    events: int
    live_tool_calls: int
    output_matches: bool
    trace_matches: bool
    unsupported: bool = False

    @property
    def passed(self) -> bool:
        return (
            not self.unsupported
            and self.output_matches
            and self.trace_matches
            and self.live_tool_calls == 0
        )


def event_playback(run_id: str) -> PlaybackResult:
    capsule = load_capsule(run_id)
    harness = load_harness(artifact_root() / capsule.harness_snapshot)
    if harness.sha != capsule.harness_sha:
        raise ReplayError("harness snapshot does not match the capsule SHA")
    replay = execute(
        capsule.task_input,
        harness,
        public_dir(capsule.fixture_id),
        fixture_id=capsule.fixture_id,
        mode="event_playback",
        cassette=load_cassette(run_id),
    )
    original = [(s.operation, s.tool_name, s.output) for s in load_spans(run_id)]
    replayed = [(s.operation, s.tool_name, s.output) for s in load_spans(replay.run_id)]
    return PlaybackResult(
        capsule_id=capsule.capsule_id,
        source_run=run_id,
        replay_run=replay.run_id,
        events=len(replayed),
        live_tool_calls=replay.live_tool_calls,
        output_matches=replay.output == capsule.recorded_output
        and replay.status == capsule.recorded_status,
        trace_matches=original == replayed,
        unsupported=bool(replay.error and replay.error.startswith("ReplayUnsupported:")),
    )


def snapshot_rerun(run_id: str, harness: Harness) -> RunRecord:
    capsule = load_capsule(run_id)
    fixture_dir = public_dir(capsule.fixture_id)
    current = get_adapter(harness.manifest.adapter).fixture_sha(fixture_dir)
    if current != capsule.fixture_sha:
        raise ReplayError(
            "fixture snapshot changed since the capsule was recorded; "
            "a rerun would not be comparable"
        )
    return execute(
        capsule.task_input,
        harness,
        fixture_dir,
        fixture_id=capsule.fixture_id,
        world=capsule.world,
    )


def checkpoint_fork(run_id: str, harness: Harness, at: int) -> RunRecord:
    """Resume ``run_id`` after ``at`` tool calls under ``harness``."""
    capsule = load_capsule(run_id)
    if capsule.world is None or capsule.checkpoints is None:
        raise ReplayError("the run has no simulated world to fork from")
    fixture_dir = public_dir(capsule.fixture_id)
    if get_adapter(harness.manifest.adapter).fixture_sha(fixture_dir) != capsule.fixture_sha:
        raise ReplayError("fixture snapshot changed since the capsule was recorded")
    world = load_world(run_id)
    checkpoints = world["checkpoints"]
    point = next((c for c in checkpoints if c["seq"] == at), None)
    if point is None:
        known = [c["seq"] for c in checkpoints]
        raise ReplayError(f"no checkpoint after call {at}; recorded: {known}")
    return execute(
        capsule.task_input,
        harness,
        fixture_dir,
        fixture_id=capsule.fixture_id,
        mode="checkpoint_fork",
        cassette=load_cassette(run_id)[:at],
        world=capsule.world,
        fork=Fork(
            source_run=run_id,
            at=at,
            state=point["state"],
            events=world["events"][: point["events"]],
            checkpoints=[c for c in checkpoints if c["seq"] <= at],
        ),
    )
