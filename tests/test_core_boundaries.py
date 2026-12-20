"""Core HEL packages must not depend on archived study scripts in ``hel.studies``."""

from __future__ import annotations

import ast
from pathlib import Path

HEL_ROOT = Path(__file__).resolve().parents[1] / "hel"


def test_core_packages_do_not_import_studies() -> None:
    violations: list[str] = []
    for path in sorted(HEL_ROOT.rglob("*.py")):
        rel = path.relative_to(HEL_ROOT).as_posix()
        if rel.startswith("studies/"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "hel.studies" or alias.name.startswith("hel.studies."):
                        violations.append(f"hel/{rel}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module == "hel.studies" or module.startswith("hel.studies."):
                    violations.append(f"hel/{rel}:{node.lineno}: from {module}")
    assert not violations, f"Core modules import hel.studies: {violations}"
