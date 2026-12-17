#!/usr/bin/env python3
"""Freeze a P14.1 offline comparison protocol in a new directory."""

from __future__ import annotations

import argparse
import json
from dataclasses import fields
from pathlib import Path
from typing import Any

from hel.core.util import write_json
from hel.studies.gear_comparison import (
    Budget,
    ComparisonRequest,
    ModelPin,
    admission,
)
from hel.studies.gear_offline import freeze_public


def _request(payload: dict[str, object]) -> ComparisonRequest:
    names = {field.name for field in fields(ComparisonRequest)}
    if set(payload) != names:
        raise ValueError("input must contain exactly the P14.1 request fields")
    values: dict[str, Any] = dict(payload)
    for key in ("optimizer", "executor"):
        values[key] = ModelPin(**values[key])
    values["budget"] = Budget(**values["budget"])
    for key in ("hel_scope", "seeds", "secondary_metrics", "allowed_mutations"):
        if not isinstance(values[key], list):
            raise ValueError(f"{key} must be an array")
        values[key] = tuple(values[key])
    return ComparisonRequest(**values)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("request", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    args = parser.parse_args()
    if args.output.exists():
        raise SystemExit("output directory must be new")
    request = _request(json.loads(args.request.read_text(encoding="utf-8")))
    frozen = freeze_public(request, args.repo)
    admitted, status = admission(frozen, args.repo)
    args.output.mkdir(parents=True)
    protocol = {**frozen.to_dict(), "protocol_sha256": frozen.protocol_sha256}
    write_json(args.output / "protocol.json", protocol)
    write_json(
        args.output / "admission.json",
        {"admitted": admitted, "status": status, "protocol_sha256": frozen.protocol_sha256},
    )
    print(status)
    print(frozen.protocol_sha256)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
