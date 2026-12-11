"""The example lab shipped with the package, and seeding it into an empty directory.

A lab root holds ``harnesses/``, ``datasets/`` and ``control/``. In a checkout those are
the repository's own directories. An installed wheel carries a copy under
``hel/_lab/`` so that ``uvx`` can start the MCP server without a clone: the server
copies that lab into the root it is given when the root is missing or empty.

The harnesses in ``harnesses/`` are the promoted ones, so a seeded lab also gets the
pinned v0.1.0 starting points under ``baselines/`` (``tests/fixtures/`` in a checkout).
Evolving one of those reproduces the loop's documented runs.
"""

from __future__ import annotations

import shutil
from pathlib import Path

LAB_DIRS = ("harnesses", "datasets", "control")
BASELINES = ("orders-agent-v0.1.0", "orders-llm-agent-v0.1.0", "search-agent-v0.1.0")


def is_lab(root: Path) -> bool:
    return all((root / d).is_dir() for d in LAB_DIRS)


def bundled_lab() -> tuple[Path, Path] | None:
    """The shipped lab and its baselines directory.

    ``hel/_lab`` and ``hel/_lab/baselines`` in a wheel; the repository and its
    ``tests/fixtures`` in a checkout.
    """
    package = Path(__file__).resolve().parents[1]
    for lab, baselines in (
        (package / "_lab", package / "_lab" / "baselines"),
        (package.parent, package.parent / "tests" / "fixtures"),
    ):
        if is_lab(lab):
            return lab, baselines
    return None


def seed_lab(root: Path) -> bool:
    """Copy the example lab into ``root`` when ``root`` is missing or empty.

    Returns True when files were copied. A root that already is a lab, or that holds
    anything else, is left untouched.
    """
    if root.exists() and (is_lab(root) or any(root.iterdir())):
        return False
    source = bundled_lab()
    if source is None:
        raise FileNotFoundError("no example lab is bundled with this installation")
    lab, baselines = source
    root.mkdir(parents=True, exist_ok=True)
    for d in LAB_DIRS:
        shutil.copytree(lab / d, root / d)
    for name in BASELINES:
        if (baselines / name).is_dir():
            shutil.copytree(baselines / name, root / "baselines" / name)
    return True
