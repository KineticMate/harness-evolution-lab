"""Prepare only the public executor and verified upstream source in a macOS sandbox."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import sysconfig
from contextlib import contextmanager
from pathlib import Path

from hel.core.harness import load_harness
from hel.core.types import EvidencePack, FailureCluster
from hel.core.util import sha256_file
from hel.evolution.proposer import ProposerContext
from hel.studies.gear_comparison import tree_sha256
from hel.studies.gear_evaluator import CATALOG
from hel.studies.gear_offline import HARNESS, HARNESS_SHA

REPO = Path(__file__).resolve().parents[1]
GEAR_TREE = "c2cf6a70148baae8b99fc33b4f3ded6f8c67c01f"
MODULES = [
    "hel/adapters/search/agent",
    "hel/adapters/search/execution",
    "hel/adapters/search/catalog_intents",
    "hel/adapters/search/intent_segments",
    "hel/adapters/search/protected_merge",
    "hel/adapters/search/contextual",
    "hel/adapters/search/intent_rank",
    "hel/adapters/search/diagnostics",
    "hel/adapters/search/index",
    "hel/adapters/search/policies",
    "hel/adapters/search/text",
    "hel/core/types",
    "hel/core/harness",
    "hel/core/util",
    "hel/observability/recorder",
    "hel/replay/gateway",
    "hel/twin/world",
    "hel/evolution/operators",
    "hel/studies/gear_comparison",
    "scripts/p14_hel",
    "scripts/p14_gear",
    "scripts/p14_worker",
    "scripts/p14_executor",
]
PACKAGES = Path(sysconfig.get_paths()["purelib"]).resolve()
DEPS = [
    "pydantic",
    "pydantic_core",
    "typing_inspection",
    "annotated_types",
    "typing_extensions.py",
    "yaml",
]


def stage_sources(gear: Path, revision: str, code: Path) -> None:
    def git(*args):
        return subprocess.check_output(
            ["git", "--no-replace-objects", "-C", gear, *args],
            text=True,
            env={"PATH": "/usr/bin:/bin", "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "file"},
        ).strip()

    if git("rev-parse", "HEAD") != revision or git("rev-parse", "HEAD:python/gear") != GEAR_TREE:
        raise ValueError("unexpected GEAR revision")
    for line in git("ls-tree", "-r", GEAR_TREE).splitlines():
        meta, name = line.split("\t")
        if not name.endswith(".py"):
            continue
        mode, kind, oid = meta.split()
        path = gear / "python/gear" / name
        if mode not in ("100644", "100755") or kind != "blob" or path.resolve() != path:
            raise ValueError("invalid upstream source")
        data = path.read_bytes()
        if hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() != oid:
            raise ValueError("modified upstream module")
        dst = code / "gear" / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
    for name in DEPS:
        src = PACKAGES / name
        dst = code / name
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"), symlinks=True)
        else:
            shutil.copyfile(src, dst)
    for module in MODULES:
        rel = module + ".py"
        destination = code
        if module.startswith("hel/adapters/") or module == "scripts/p14_executor":
            destination = code.parent / "executor-only"
        dst = destination / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / rel, dst)


def stage_fixture(root: Path) -> dict[str, str]:
    from hel.adapters.search.proposer import HeuristicSearchProposer

    baseline = shutil.copytree(REPO / HARNESS, root / "harness", symlinks=True)
    if tree_sha256(baseline) != HARNESS_SHA:
        raise ValueError("baseline changed")
    catalog = root / "datasets/search-v1/catalog.json"
    catalog.parent.mkdir(parents=True)
    shutil.copyfile(REPO / "datasets/search-v1/catalog.json", catalog)
    if sha256_file(catalog) != CATALOG:
        raise ValueError("catalog changed")
    # Fixed trigger only. No DEV observations, task counts or labels drive this proposal.
    harness = load_harness(baseline)
    policy = "policies/constraints.yaml"
    cluster = FailureCluster(
        cluster_id="protocol",
        category="constraint_lost",
        count=0,
        sample_size=0,
        severity="synthetic",
        trace_ids=[],
        observed_pattern="fixed operator",
        linked_artifacts=[],
        examples=[],
    )
    evidence = EvidencePack(
        harness_sha=harness.sha, dataset={}, baseline_metrics={}, clusters=[cluster], constraints={}
    )
    context = ProposerContext(
        evidence, harness.manifest, harness.sha, {policy: harness.read(policy)}
    )
    (proposal,) = HeuristicSearchProposer().propose(context, 1)
    if proposal.mechanism != "constraint-filter" or set(proposal.edits) != {policy}:
        raise ValueError("unapproved mutation")
    candidate = shutil.copytree(baseline, root / "candidate")
    (candidate / policy).write_text(proposal.edits[policy])
    return {"baseline": HARNESS_SHA, "candidate": tree_sha256(candidate)}


@contextmanager
def worker(engine: str, code: Path, root: Path):
    python = Path(sys.executable).resolve()
    allowed = [
        root,
        code,
        Path(sys.base_prefix).resolve(),
        Path("/usr/lib"),
        Path("/System/Library"),
        Path("/dev/null"),
        Path("/dev/urandom"),
    ]
    if engine == "executor":
        allowed.append(code.parent / "executor-only")
    reads = " ".join(f"(subpath {json.dumps(str(p))})" for p in allowed)
    profile = f"(version 1)(deny default)(allow sysctl-read)(allow file-read* {reads})"
    cmd = [
        python,
        "-ISBu",
        code / "scripts/p14_worker.py",
        code,
        profile,
        engine,
    ]
    with subprocess.Popen(
        cmd,
        cwd=root,
        env={"HOME": str(root), "PATH": "/usr/bin:/bin"},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as proc:
        try:
            if receive(proc) != {"ready": engine}:
                raise ValueError("sandbox did not start")
            yield proc
        finally:
            if proc.poll() is None:
                proc.kill()


def receive(proc):
    line = proc.stdout.readline(1024 * 1024)
    if not line.endswith(b"\n"):
        raise ValueError(f"missing or oversized worker receipt {proc.poll()}")
    return json.loads(line)


def send(proc, text):
    proc.stdin.write((text + "\n").encode())
    proc.stdin.flush()
