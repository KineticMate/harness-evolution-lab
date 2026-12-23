"""Save finished runs in ``.hel/``, readable by the user only and without secret values."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from hel.check.runner import RunRecord
from hel.check.versions import RESULTS_FOLDER

STDERR_KEPT = 4096

SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASS|CREDENTIAL|AUTH|PRIVATE|DSN|DATABASE", re.I)
# Secrets that no variable names: common key formats, bearer tokens and passwords in addresses.
SECRET_SHAPE = re.compile(
    r"\b(?:sk|pk|rk|ghp|gho|ghs|github_pat|xox[a-z]|AKIA)[-_A-Za-z0-9]{12,}"
    r"|(?<=Bearer )\S+|(?<=://)[^/\s:@]*:[^/\s@]+(?=@)"
)
ENV_LINE = re.compile(
    r"""^\s*(?:export\s+)?([\w.-]+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|'([^']*)'|(.*?))\s*(?:\s\#.*)?$""",
    re.MULTILINE,
)


class Store:
    """The saved runs of one check: one JSON object per line, in the order of the runs."""

    def __init__(self, folder: Path, projects: Iterable[Path]) -> None:
        home = folder / RESULTS_FOLDER
        home.mkdir(mode=0o700, exist_ok=True)
        home.chmod(0o700)
        # Keeps the folder out of git without a change to the user's own ignore file.
        (home / ".gitignore").write_text("*\n")
        self.path = home / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:6]}.jsonl"
        self._secrets = _secret_values(projects)

    def save(self, record: RunRecord) -> None:
        row = asdict(record)
        if record.error is not None:
            row["error"] = self._clean(record.error)
        # Cut after cleaning. The other way round, the end of a cut secret would stay.
        row["stderr"] = self._clean(record.stderr).encode()[-STDERR_KEPT:].decode(errors="ignore")
        opened = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(opened, "a") as file:
            file.write(json.dumps(row) + "\n")

    def _clean(self, text: str) -> str:
        for value, name in self._secrets:
            text = text.replace(value, f"[{name}]")
        return SECRET_SHAPE.sub("[secret]", text)


def _secret_values(projects: Iterable[Path]) -> list[tuple[str, str]]:
    """Values of secret variables with their names, the longest first."""
    named = [pair for pair in os.environ.items() if SECRET_NAME.search(pair[0])]
    for path in (path for project in projects for path in project.glob(".env*") if path.is_file()):
        for name, *values in ENV_LINE.findall(path.read_text(encoding="utf-8", errors="replace")):
            named.append((name, "".join(values)))
    # An .env file can hold a secret under any name. Its short values, such as a port, stay.
    secrets = {
        value: name for name, value in named if len(value) >= (4 if SECRET_NAME.search(name) else 8)
    }
    return sorted(secrets.items(), key=lambda pair: -len(pair[0]))
