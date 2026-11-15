"""Replay modes with explicit guarantees.

``event_playback``  re-executes the agent against the recorded tool cassette. No
                    tool implementation is called; the output must match the
                    recording. Verifies the trace, not a new harness.
``snapshot_rerun``  runs a (possibly different) harness live against the *same*
                    fixture snapshot, verified by checksum.

``checkpoint_fork`` is intentionally not implemented yet: the search agent has a
single linear pass and no mutable world state to fork from.
"""

from __future__ import annotations

from dataclasses import dataclass

from hel.core.adapter import get_adapter
from hel.core.harness import Harness, load_harness
from hel.core.types import RunRecord
from hel.core.util import artifact_root
from hel.evaluation.datasets import public_dir
from hel.evaluation.runner import execute, load_capsule, load_cassette, load_spans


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

    @property
    def passed(self) -> bool:
        return self.output_matches and self.trace_matches and self.live_tool_calls == 0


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
    return execute(capsule.task_input, harness, fixture_dir, fixture_id=capsule.fixture_id)
