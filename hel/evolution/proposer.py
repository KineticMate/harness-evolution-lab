"""Proposer contract.

A proposer is a pure function from sanitised evidence and the current contents of
the *mutable* harness files to a list of proposals. It receives no filesystem
handle, no dataset object and no scorer, and it returns data (new file contents),
never code to execute. That is the main reason candidates need no OS sandbox in
this version: the editable surface is declarative and schema-validated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from hel.core.types import Attempt, EvidencePack, HarnessManifest, Proposal


@dataclass(frozen=True)
class ProposerContext:
    evidence: EvidencePack
    manifest: HarnessManifest
    base_harness_sha: str
    mutable_files: dict[str, str]  # only files listed in allowed_mutations
    # Earlier attempts and their measured outcome: case-level evidence from DEV only;
    # from held-out tasks only the aggregate gate reasons, never cases.
    history: list[Attempt] = field(default_factory=list)


class Proposer(Protocol):
    name: str
    learns_from_history: bool  # True: worth another round after NO_CHANGE

    def propose(self, context: ProposerContext, count: int) -> list[Proposal]: ...
