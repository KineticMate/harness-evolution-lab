"""Proposer contract.

A proposer is a pure function from sanitised evidence and the current contents of
the *mutable* harness files to a list of proposals. It receives no filesystem
handle, no dataset object and no scorer, and it returns data (new file contents),
never code to execute. That is the main reason candidates need no OS sandbox in
this version: the editable surface is declarative and schema-validated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from hel.core.types import Attempt, EvidencePack, HarnessManifest, Proposal

if TYPE_CHECKING:
    from hel.evolution.experience import MemoryLesson


@dataclass(frozen=True)
class ProposerContext:
    evidence: EvidencePack
    manifest: HarnessManifest
    base_harness_sha: str
    mutable_files: dict[str, str]  # only files listed in allowed_mutations
    # Earlier attempts and their measured outcome: case-level evidence from DEV only;
    # SELECTION and SEALED verdicts stay outside proposal history.
    history: list[Attempt] = field(default_factory=list)
    # Optional cross-generation DEV-only lessons (anchor / avoid) from lineage memory.
    lessons: list[MemoryLesson] = field(default_factory=list)
    # Optional DEV-only evolving research notebook synthesized across rounds.
    notebook: str = ""


class Proposer(Protocol):
    name: str
    learns_from_history: bool  # True: worth another round after NO_CHANGE

    def propose(self, context: ProposerContext, count: int) -> list[Proposal]: ...
