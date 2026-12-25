"""Save finished runs in ``.hel/``, readable by the user only and without secret values."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import suppress
from dataclasses import asdict, replace
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from hel.check.copies import RESULTS_FOLDER
from hel.check.cost import Costs
from hel.check.environment import INSTALLED
from hel.check.runner import RunRecord
from hel.check.settings import CheckError

STDERR_KEPT = 4096

SECRET_NAME = re.compile(
    r"KEY|TOKEN|SECRET|PASS|_PWD|CREDENTIAL|AUTH|PRIVATE|DSN|DATABASE|CONN", re.I
)
# Values of a switch, such as TOKENIZERS_PARALLELISM. Without them an error is hard to read.
ORDINARY = {"true", "false", "none", "null"}
# Secrets that no variable names: common key formats, bearer tokens, passwords in addresses and
# private keys.
SECRET_SHAPE = re.compile(
    r"\b(?:(?:sk|pk|rk|gh[ops])[-_]|github_pat|xox[a-z]|AKIA)[-_A-Za-z0-9]{12,}"
    r"|(?<=Bearer )\S+|(?<=://)[^/\s:@]*:[^/\s@]+(?=@)"
    r"|(?s:-----BEGIN [A-Z ]*PRIVATE KEY.*?-----END [A-Z ]*PRIVATE KEY)"
)
ENV_LINE = re.compile(
    r"""^[ \t]*(?:export[ \t]+)?([\w.-]+)[ \t]*=[ \t]*"""
    r"""(?:"((?:[^"\\]|\\.)*)"|'([^']*)'|(.*?))[ \t]*(?:[ \t]\#.*)?$""",
    re.MULTILINE,
)


class Store:
    """The saved runs of one check: one JSON object per line, in the order they finished in."""

    def __init__(
        self, folder: Path, copies: Iterable[Path], as_original: Callable[[str], str]
    ) -> None:
        home = folder / RESULTS_FOLDER
        if home.is_symlink():
            raise CheckError(
                f"{home} is a link, and HEL changes only its own folder. Delete the link."
            )
        home.mkdir(mode=0o700, exist_ok=True)
        home.chmod(0o700)
        # Keeps the folder out of git without a change to the user's own ignore file.
        (home / ".gitignore").write_text("*\n")
        self.path = home / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:6]}.jsonl"
        self._secrets = _secret_values(copies, as_original)

    def save(self, record: RunRecord) -> RunRecord:
        """Return the record without secrets, except in the names of the broken rules. Two rules can
        have the same name without them, and each one counts for itself."""
        # Cut after cleaning. The other way round, the end of a cut secret would stay.
        end = self.clean(record.stderr).encode()[-STDERR_KEPT:].decode(errors="ignore")
        error = None if record.error is None else self.clean(record.error)
        record = replace(record, error=error, stderr=end)
        saved = asdict(record) | {"broken_rules": list(map(self.clean, record.broken_rules))}
        opened = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(opened, "a") as file:
            file.write(json.dumps(saved) + "\n")
        return record

    def clean(self, text: str) -> str:
        for value, name in self._secrets:
            text = text.replace(value, f"[{name}]")
        return SECRET_SHAPE.sub("[secret]", text)


def saved_costs(folder: Path) -> tuple[list[int], str]:
    """What the runs of the newest saved check with a cost report cost, and the name of its file.
    Nothing in this folder may stop a check, because other versions of HEL write into it too."""
    files = []
    for path in (folder / RESULTS_FOLDER).glob("*.jsonl"):
        with suppress(OSError):
            if path.is_file():
                files.append((path.stat().st_mtime_ns, path))
    for _, path in sorted(files, reverse=True):
        costs = Costs([])
        with suppress(OSError), path.open("rb") as lines:
            for line in lines:
                with suppress(ValueError, RecursionError):
                    run = json.loads(line)
                    if isinstance(run, dict) and "cost_usd" in run:
                        costs.started += 1
                        costs.report(run["cost_usd"])
        if costs.reported:
            return costs.so_far(), f"{RESULTS_FOLDER}/{path.name}"
    return [], ""


def _secret_values(
    copies: Iterable[Path], as_original: Callable[[str], str]
) -> list[tuple[str, str]]:
    """Values of secret variables with their names, the longest first. If a value holds the path of
    the project, a run prints it with the spelling that ``as_original`` gives."""
    named = [pair for pair in os.environ.items() if SECRET_NAME.search(pair[0])]
    for path in (path for copy in copies for path in _env_files(copy)):
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        for name, *values in ENV_LINE.findall(text):
            named.append((name, "".join(values)))
    # An .env file can hold a secret under any name. Its short values, such as a port, stay.
    secrets = {
        form: name
        for name, value in named
        for form in (*_forms(value), *_forms(as_original(value)))
        if len(form) >= (4 if SECRET_NAME.search(name) else 8)
        and form.strip().lower() not in ORDINARY
    }
    return sorted(secrets.items(), key=lambda pair: -len(pair[0]))


def _env_files(copy: Path) -> Iterator[Path]:
    for folder, names, files in os.walk(copy):
        names[:] = [name for name in names if name not in INSTALLED]
        for path in (Path(folder, name) for name in files if name.startswith(".env")):
            if path.is_file():
                yield path


def _forms(value: str) -> Iterator[str]:
    """What a program can print: the value as it is, with real line breaks, in JSON, in a URL."""
    decoded = re.sub(r"\\(.)", lambda mark: {"n": "\n", "r": "\r"}.get(mark[1], mark[1]), value)
    for text in (value, decoded):
        yield text
        yield json.dumps(text)[1:-1]
        yield json.dumps(text, ensure_ascii=False)[1:-1]
        yield quote(text, safe="")
