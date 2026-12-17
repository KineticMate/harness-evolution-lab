"""Reproduce the local memory, tool and synthetic helpdesk checks. No external API."""

import argparse
from pathlib import Path
from typing import Any

from hel.core.util import read_json, write_json
from hel.runtime import handoff, memory_study, tool_study
from hel.runtime.helpdesk import RESPONSES
from hel.runtime.trace import save_trace


def run(out: Path) -> dict[str, Any]:
    out.mkdir(parents=True, exist_ok=False)
    memory = memory_study.run_study()
    write_json(out / "memory.json", memory)
    memory_study.replay_study(read_json(out / "memory.json"))
    tools = tool_study.run_study()
    write_json(out / "tools.json", tools)
    tool_study.replay_study(read_json(out / "tools.json"))
    rows = []
    for name in (*RESPONSES, "cancel", "stale", "missing_skill"):
        options: dict[str, Any] = {"mode": name} if name in RESPONSES else {name: True}
        original = handoff.record(**options)
        path = out / f"{name}.json"
        checksum = save_trace(path, original)
        replay = handoff.replay(path)
        if original.model_dump(mode="json") != replay.model_dump(mode="json"):
            raise ValueError(f"{name} evidence mismatch")
        if len(replay.cassette) != len(replay.result["findings"]):
            raise ValueError(f"{name} missing verification")
        rows.append(
            {
                "case": name,
                "status": replay.result["status"],
                "writes": replay.result["observed_writes"],
                "reconcile": replay.result["reconciliation_required"],
                "tools": len(replay.cassette),
                "delivery_attempts": sum(c.output.get("attempts", 0) for c in replay.cassette),
                "sha256": checksum,
            }
        )
    report = {
        "memory": memory["metrics"],
        "tools": tools["metrics"],
        "handoff": rows,
        "provider_calls": 0,
        "live_delivery": False,
    }
    write_json(out / "summary.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="New local evidence directory")
    print(run(parser.parse_args().out))
