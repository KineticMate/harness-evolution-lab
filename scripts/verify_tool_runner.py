#!/usr/bin/env python3
"""Offline P9 runner contract check. This script never invokes Docker."""

from __future__ import annotations

import json

from hel.control.tool_runner import reference_cases

if __name__ == "__main__":
    print(
        json.dumps(
            {
                "candidate_execution": "disabled",
                "docker_invoked": False,
                "reference_cases": len(reference_cases()),
            },
            sort_keys=True,
        )
    )
