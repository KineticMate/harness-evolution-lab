"""Local release-tree preflight. Print file names only, never matched values."""

from __future__ import annotations

import gzip
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRET = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----|"
    rb"(?:sk-(?:ant-|proj-)?|github_pat_|gh[pousr]_|xox[baprs]-)[a-zA-Z0-9_-]{20,}|"
    rb"AKIA[A-Z0-9]{16}|"
    rb"(?i:(?:api[_-]?key|password|access[_-]?token|client[_-]?secret)\s*[\"']?\s*[:=]"
    rb"\s*[\"']?[a-zA-Z0-9_+/=.-]{20,})"
)


def findings(path: Path) -> list[str]:
    if path.is_symlink() or path.name.startswith(".env") or path.suffix in {".pem", ".key", ".p12"}:
        return ["private path or symlink"]
    if (
        set(path.parts) & {"artifacts", ".sealed", "private-artifacts"}
        or path.name == "sealed.jsonl"
    ):
        return ["runtime or private data"]
    if not path.is_file():
        return ["missing file"]
    payload = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
    return ["credential pattern"] if SECRET.search(payload) else []


def main() -> int:
    files = (
        subprocess.check_output(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT
        )
        .decode()
        .split("\0")
    )
    issues = []
    for name in filter(None, files):
        issues.extend((name, reason) for reason in findings(ROOT / name))
    for name, marker in {
        "LICENSE": "Apache License",
        "hel/adapters/tau_retail/data/LICENSE": "Permission is hereby granted",
        "hel/adapters/tau_retail/data/SOURCE.md": "59a200c6d575d595120f1cb70fea53cef0632f6b",
        "tests/fixtures/harbor-hello-hitch-v0.2.19/SOURCE.md": (
            "4c884898e880655312858e8be1d67b091ac8a52b"
        ),
    }.items():
        if marker not in (ROOT / name).read_text():
            issues.append((name, "missing provenance marker"))
    print(f"Checked {len(files) - 1} paths, {len(issues)} findings")
    for item in issues:
        print(*item)
    return int(bool(issues))


if __name__ == "__main__":
    raise SystemExit(main())
