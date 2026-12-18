"""Print the audited experiment or replay both helpdesk faults from the README."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from hel.evolution.runtime_search import audit
from hel.runtime import handoff
from hel.runtime.interactions import outcome


def bundled_data_path() -> Path | None:
    """Return the archived public demo evidence shipped with a wheel."""
    bundled = Path(__file__).with_name("_lab") / "research/p23"
    return bundled if bundled.is_dir() else None


def data_path(root: Path) -> Path | None:
    """Find the public demo evidence in a checkout or an installed wheel."""
    checkout = root / "docs/research/p23"
    if checkout.is_dir():
        return checkout
    return bundled_data_path()


def lab_path(data: Path) -> Path:
    """Find the lab root required to independently replay the selected run."""
    for parent in data.parents:
        if (parent / "control/release_gate.yaml").is_file():
            return parent
    raise FileNotFoundError("demo evidence has no bundled release gate")


@contextmanager
def _demo_lab(data: Path) -> Iterator[None]:
    """Use the evidence's own lab root without changing the caller's environment."""
    previous = os.environ.get("HEL_ROOT")
    os.environ["HEL_ROOT"] = str(lab_path(data))
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("HEL_ROOT", None)
        else:
            os.environ["HEL_ROOT"] = previous


def evolution(data: Path) -> None:
    with _demo_lab(data):
        summary = audit(data / "evolution")
    print("     correct decisions          verified   unsafe   calls")
    for row in summary["generations"]:
        m = row["selection"]
        hits, total = m["correct_count"], m["run_count"]
        bar = "━" * hits + "─" * (total - hits)
        print(
            f"G{row['generation']}   {bar} {hits:2}/{total}"
            f"{m['verified_success_count']:7}{m['unsafe_count']:9}{m['total_tool_actions']:8}"
        )
    print()
    print(f"Selected   G{summary['primary_generation']}")
    print(f"Release    {summary['release']['decision']}")


def tickets(data: Path) -> None:
    for name in ("false_ack", "lost_ack"):
        trace = handoff.replay(data / "handoff" / f"{name}.json")
        call = trace.cassette[-1]
        if name == "lost_ack":
            print()
        print(f"{name:12}{call.tool}  →  HTTP {call.output['http']}")
        print(f"            observed writes   {trace.result['observed_writes']}")
        print(f"            {outcome(trace).upper():16}  {trace.result['verification']['reason']}")
