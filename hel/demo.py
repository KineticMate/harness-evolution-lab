"""Print the audited experiment or replay both helpdesk faults from the README."""

from pathlib import Path

from hel.evolution.runtime_search import audit
from hel.runtime import handoff
from hel.runtime.interactions import outcome


def evolution(data: Path) -> None:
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
