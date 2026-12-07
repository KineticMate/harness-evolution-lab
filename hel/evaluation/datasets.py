"""Dataset registry: physically separated splits with checksums.

``dev`` and ``selection`` live in the repository under ``datasets/<id>/``. The
``sealed`` split lives outside the checkout (``HEL_SEALED_DIR``) and can only be
loaded by the trusted release runner process.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hel.core.types import Split, Task
from hel.core.util import read_json, read_jsonl, repo_root, sha256_file, write_json, write_jsonl

MANIFEST = "MANIFEST.json"
TRUSTED_ENV = "HEL_TRUSTED_RELEASE_RUNNER"


class DatasetError(ValueError):
    pass


class SealedAccessDenied(PermissionError):
    pass


@dataclass(frozen=True)
class Dataset:
    dataset_id: str
    version: str
    split: Split
    checksum: str
    fixture_dir: Path
    tasks: list[Task]

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.dataset_id,
            "version": self.version,
            "split": self.split,
            "checksum": self.checksum,
            "n_tasks": len(self.tasks),
            "n_families": len({t.family_id for t in self.tasks}),
        }


def public_dir(dataset_id: str) -> Path:
    return repo_root() / "datasets" / dataset_id


def sealed_dir(dataset_id: str) -> Path:
    base = os.environ.get("HEL_SEALED_DIR") or str(Path.home() / ".hel" / "sealed")
    return Path(base).resolve() / dataset_id


def load_dataset(dataset_id: str, split: Split) -> Dataset:
    if split == "sealed":
        if os.environ.get(TRUSTED_ENV) != "1":
            raise SealedAccessDenied(
                "the sealed split can only be loaded by the trusted release runner"
            )
        directory = sealed_dir(dataset_id)
    else:
        directory = public_dir(dataset_id)
    path = directory / f"{split}.jsonl"
    manifest_path = directory / MANIFEST
    if not path.is_file() or not manifest_path.is_file():
        raise DatasetError(f"dataset split not found: {path} (run `hel dataset build`)")
    manifest = read_json(manifest_path)
    checksum = sha256_file(path)
    if manifest["checksums"].get(f"{split}.jsonl") != checksum:
        raise DatasetError(f"checksum mismatch for {path}; the split was modified")
    tasks = [Task.model_validate(row) for row in read_jsonl(path)]
    if any(t.split != split for t in tasks):
        raise DatasetError(f"{path} contains tasks from another split")
    fixture_dir = public_dir(dataset_id)
    return Dataset(dataset_id, manifest["version"], split, checksum, fixture_dir, tasks)


def write_dataset(
    dataset_id: str,
    version: str,
    catalog: Any,  # the fixture every task of the dataset shares (catalog, service contract)
    splits: dict[str, list[dict[str, Any]]],
) -> dict[str, Path]:
    """Write public splits into the repo and the sealed split outside of it."""
    families: dict[str, set[str]] = {
        s: {t["family_id"] for t in rows} for s, rows in splits.items()
    }
    for a in families:
        for b in families:
            if a < b and families[a] & families[b]:
                raise DatasetError(f"family leak between {a} and {b}: {families[a] & families[b]}")
    public, sealed = public_dir(dataset_id), sealed_dir(dataset_id)
    write_json(public / "catalog.json", catalog)
    for split in ("dev", "selection"):
        write_jsonl(public / f"{split}.jsonl", splits[split])
    write_json(
        public / MANIFEST,
        {
            "id": dataset_id,
            "version": version,
            "checksums": {
                name: sha256_file(public / name)
                for name in ("catalog.json", "dev.jsonl", "selection.jsonl")
            },
            "counts": {s: len(splits[s]) for s in ("dev", "selection")},
        },
    )
    write_jsonl(sealed / "sealed.jsonl", splits["sealed"])
    write_json(
        sealed / MANIFEST,
        {
            "id": dataset_id,
            "version": version,
            "checksums": {"sealed.jsonl": sha256_file(sealed / "sealed.jsonl")},
            "counts": {"sealed": len(splits["sealed"])},
        },
    )
    return {"public": public, "sealed": sealed}
