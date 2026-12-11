"""Build a dataset of build tasks from a lab and a split file (``hel dataset lab``).

The split file is written by a person: which task goes to which split, and which tasks
form a family. HEL does not choose the split, because that is a study decision.

    dataset_id: lab-v1
    version: "2026-12-11"
    cli: lab                      # the lab's command, relative to the lab root
    splits:
      dev:
        - {task: tea-card}                        # family and category default
        - {task: tea-menu, family: tea, category: menu}
      selection: [...]
      sealed: [...]

``family`` defaults to the task id and ``category`` to the task's product. The catalog
keeps a hash of every task file and picture: a task that changes in the lab afterwards
is refused at run time.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from hel.adapters.artifact_lab import lab
from hel.adapters.artifact_lab.agent import CONTRACT
from hel.evaluation.datasets import DatasetError

SPLITS = ("dev", "selection", "sealed")


def build(spec_file: Path) -> tuple[str, str, dict[str, Any], dict[str, list[dict[str, Any]]]]:
    """Returns (dataset id, version, catalog, rows per split) for ``write_dataset``."""
    spec = yaml.safe_load(spec_file.read_text())
    if not isinstance(spec, dict) or not isinstance(spec.get("splits"), dict):
        raise DatasetError(f"{spec_file}: expected a mapping with `splits`")
    dataset_id, version, cli = str(spec["dataset_id"]), str(spec["version"]), str(spec["cli"])
    unknown = set(spec["splits"]) - set(SPLITS)
    if unknown:
        raise DatasetError(f"{spec_file}: unknown splits {sorted(unknown)}")
    root = lab.lab_root()
    catalog: dict[str, Any] = {"contract": CONTRACT, "cli": cli, "tasks": {}}
    splits: dict[str, list[dict[str, Any]]] = {s: [] for s in SPLITS}
    for split in SPLITS:
        for entry in spec["splits"].get(split) or []:
            name = str(entry["task"])
            if name in catalog["tasks"]:
                raise DatasetError(f"task {name!r} is listed twice")
            task_dir = f"tasks/{name}"
            task = lab.read_json(lab.inside(root, task_dir) / "task.json")
            sides = lab.sides_of(root, cli, task_dir)
            catalog["tasks"][name] = {
                "dir": task_dir,
                "sides": sides,
                "sha": lab.task_sha(root, task_dir),
            }
            splits[split].append(
                {
                    "id": name,
                    "family_id": str(entry.get("family", name)),
                    "category": str(entry.get("category", task["product"])),
                    "split": split,
                    "dataset_version": version,
                    "query": name,  # the builder reads the task from the lab
                    "artifact": {"sides": sides},
                }
            )
    return dataset_id, version, catalog, splits
