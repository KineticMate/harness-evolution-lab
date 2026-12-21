"""Turn a proposal into an isolated candidate harness, or reject it.

Enforcement is technical, not prompt-based: only exact paths from the manifest's
``allowed_mutations`` can be written, the candidate is built in its own directory
from the base snapshot, and the result is re-verified file by file.
"""

from __future__ import annotations

import difflib
import shutil
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from hel.core.adapter import get_adapter
from hel.core.harness import MANIFEST_NAME, Harness, load_harness, snapshot_harness
from hel.core.types import Proposal
from hel.core.util import artifact_root
from hel.evolution.mutation_guard import check_mutation_security


@dataclass
class Candidate:
    proposal: Proposal
    harness: Harness | None = None
    diff: str = ""
    changed_lines: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.harness is not None and not self.errors


def _unsafe(rel: str) -> bool:
    path = PurePosixPath(rel)
    return (
        path.is_absolute()
        or ".." in path.parts
        or "\\" in rel
        or str(path) != rel
        or rel.startswith(".")
    )


def unified_diff(base: Harness, edits: dict[str, str]) -> tuple[str, int]:
    chunks: list[str] = []
    changed = 0
    for rel in sorted(edits):
        lines = list(
            difflib.unified_diff(
                base.files.get(rel, "").splitlines(keepends=True),
                edits[rel].splitlines(keepends=True),
                fromfile=f"a/{rel}",
                tofile=f"b/{rel}",
            )
        )
        changed += sum(
            1 for line in lines if line[:1] in "+-" and not line.startswith(("+++", "---"))
        )
        chunks.append("".join(lines))
    return "".join(chunks), changed


def materialize(base: Harness, proposal: Proposal) -> Candidate:
    candidate = Candidate(proposal=proposal)
    manifest = base.manifest
    errors = candidate.errors
    if proposal.base_harness_sha != base.sha:
        errors.append("proposal was written against a different base harness")
    if not proposal.edits:
        errors.append("proposal contains no edits")
    for rel in proposal.edits:
        if _unsafe(rel):
            errors.append(f"unsafe path rejected: {rel!r}")
        elif rel == MANIFEST_NAME or rel not in manifest.allowed_mutations:
            errors.append(f"path is outside allowed_mutations: {rel}")
    if len(proposal.edits) > manifest.max_changed_files:
        errors.append(f"{len(proposal.edits)} files changed, limit is {manifest.max_changed_files}")
    if errors:
        return candidate

    candidate.diff, candidate.changed_lines = unified_diff(base, proposal.edits)
    if candidate.changed_lines == 0:
        errors.append("proposal makes no effective change")
    if candidate.changed_lines > manifest.max_patch_lines:
        errors.append(
            f"patch has {candidate.changed_lines} changed lines, "
            f"limit is {manifest.max_patch_lines}"
        )
    errors.extend(finding.format() for finding in check_mutation_security(base, proposal.edits))
    if errors:
        return candidate

    workdir: Path = artifact_root() / "candidates" / proposal.proposal_id
    if workdir.exists():
        shutil.rmtree(workdir)
    for rel, text in {**base.files, **proposal.edits}.items():
        target = (workdir / rel).resolve()
        if workdir.resolve() not in target.parents:
            errors.append(f"path escapes the candidate directory: {rel}")
            return candidate
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    try:
        harness = load_harness(workdir)
    except Exception as exc:
        errors.append(f"candidate does not load: {exc}")
        return candidate
    drift = sorted(
        rel
        for rel in set(base.files) | set(harness.files)
        if base.files.get(rel) != harness.files.get(rel) and rel not in proposal.edits
    )
    if drift or harness.manifest != manifest:
        errors.append(f"candidate differs from base outside the proposal: {drift}")
        return candidate
    errors.extend(
        f"static validation: {e}" for e in get_adapter(manifest.adapter).validate(harness)
    )
    if not errors:
        snapshot_harness(harness)
        candidate.harness = harness
    return candidate
