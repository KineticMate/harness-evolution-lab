"""Versioned harness loading.

A harness is a directory of declarative files plus ``harness.yaml``. Its identity is
the SHA-256 over every file (path + bytes), so the same SHA always reproduces the
same behaviour-relevant configuration.
"""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from pathlib import Path

import yaml

from hel.core.types import HarnessManifest
from hel.core.util import artifact_root

MANIFEST_NAME = "harness.yaml"


class HarnessError(ValueError):
    pass


@dataclass(frozen=True)
class Harness:
    root: Path
    manifest: HarnessManifest
    files: dict[str, str]  # relative posix path -> text, excluding nothing
    sha: str

    @property
    def short_sha(self) -> str:
        return self.sha[:12]

    def read(self, rel: str) -> str:
        try:
            return self.files[rel]
        except KeyError as exc:
            raise HarnessError(f"harness file missing: {rel}") from exc

    def yaml(self, rel: str) -> dict[str, object]:
        data = yaml.safe_load(self.read(rel))
        if not isinstance(data, dict):
            raise HarnessError(f"{rel}: expected a YAML mapping")
        return data


def _collect(root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise HarnessError(f"symlinks are not allowed in a harness: {path}")
        if path.is_file():
            files[path.relative_to(root).as_posix()] = path.read_text()
    return files


def compute_sha(files: dict[str, str]) -> str:
    digest = hashlib.sha256()
    for rel in sorted(files):
        digest.update(rel.encode())
        digest.update(b"\0")
        digest.update(files[rel].encode())
        digest.update(b"\0")
    return digest.hexdigest()


def load_harness(root: Path) -> Harness:
    root = root.resolve()
    if not (root / MANIFEST_NAME).is_file():
        raise HarnessError(f"no {MANIFEST_NAME} in {root}")
    files = _collect(root)
    raw = yaml.safe_load(files[MANIFEST_NAME])
    try:
        manifest = HarnessManifest.model_validate(raw)
    except Exception as exc:  # pydantic.ValidationError
        raise HarnessError(f"invalid {MANIFEST_NAME}: {exc}") from exc
    for rel in manifest.allowed_mutations:
        if rel not in files:
            raise HarnessError(f"allowed_mutations lists a missing file: {rel}")
        if rel == MANIFEST_NAME:
            raise HarnessError("the manifest itself can never be mutable")
    return Harness(root=root, manifest=manifest, files=files, sha=compute_sha(files))


def snapshot_harness(harness: Harness) -> Path:
    """Persist an immutable, content-addressed copy; returns its directory."""
    dest = artifact_root() / "harnesses" / harness.sha
    if not dest.exists():
        tmp = dest.with_name(dest.name + ".tmp")
        if tmp.exists():
            shutil.rmtree(tmp)
        for rel, text in harness.files.items():
            target = tmp / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        tmp.rename(dest)
    return dest


def resolve_harness(ref: str) -> Harness:
    """Accept a directory path or a (prefix of a) snapshot SHA."""
    path = Path(ref)
    if path.is_dir():
        return load_harness(path)
    store = artifact_root() / "harnesses"
    matches = [p for p in store.glob(f"{ref}*") if p.is_dir()] if store.exists() else []
    if len(matches) == 1:
        return load_harness(matches[0])
    raise HarnessError(f"cannot resolve harness reference {ref!r} ({len(matches)} matches)")
