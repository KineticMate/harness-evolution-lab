"""Proposer contract.

A proposer is a pure function from sanitised evidence and the current contents of
the *mutable* harness files to a list of proposals. It receives no filesystem
handle, no dataset object and no scorer, and it returns data (new file contents),
never code to execute. That is the main reason candidates need no OS sandbox in
this version: the editable surface is declarative and schema-validated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from hel.core.types import EvidencePack, HarnessManifest, Proposal


@dataclass(frozen=True)
class ProposerContext:
    evidence: EvidencePack
    manifest: HarnessManifest
    base_harness_sha: str
    mutable_files: dict[str, str]  # only files listed in allowed_mutations


class Proposer(Protocol):
    name: str

    def propose(self, context: ProposerContext, count: int) -> list[Proposal]: ...
