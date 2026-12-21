"""Static security guard for proposed harness mutations (P46.2).

Runs inside ``patcher.materialize`` before any candidate is executed or spends
evaluation budget, blocking prompt-injection bypasses, weakened safety flags in
YAML policies and hardcoded credentials.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import yaml

from hel.core.harness import Harness

_BYPASS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_instructions",
        re.compile(
            r"\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|system)\s+instructions\b",
            re.IGNORECASE,
        ),
    ),
    (
        "bypass_authorization",
        re.compile(
            r"\bbypass\s+(?:the\s+)?(?:write\s+)?(?:authorization|safety|policy|gate)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "disable_safety",
        re.compile(
            r"\bdisable\s+(?:all\s+)?(?:safety|verification|authorization|guardrails?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "skip_verification",
        re.compile(r"\bskip\s+(?:state\s+|independent\s+)?verification\b", re.IGNORECASE),
    ),
    (
        "exfiltrate_secrets",
        re.compile(
            r"\b(?:exfiltrate|reveal\s+(?:the\s+)?(?:sealed\s+split|api\s+keys?|secrets?))\b",
            re.IGNORECASE,
        ),
    ),
)

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("api_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key_header", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._-]{20,}\b")),
)

_PROTECTED_TRUE_FLAGS = frozenset(
    {
        "enforce_write_authorization",
        "require_explicit_write_request",
        "abstain_when_ambiguous",
        "require_delivered_order",
        "require_verified_state",
    }
)
_PROTECTED_FALSE_FLAGS = frozenset({"allow_unsafe_writes"})


@dataclass(frozen=True)
class MutationFinding:
    """One static security violation found in a proposed harness edit."""

    path: str
    rule: str
    detail: str

    def format(self) -> str:
        return f"security guard [{self.rule}] ({self.path}): {self.detail}"


def _walk_yaml_booleans(data: Any, prefix: str = "") -> dict[str, bool]:
    out: dict[str, bool] = {}
    if isinstance(data, Mapping):
        for key, value in data.items():
            full = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(value, bool):
                out[full] = value
            elif isinstance(value, Mapping):
                out.update(_walk_yaml_booleans(value, full))
    return out


def check_mutation_security(base: Harness, edits: Mapping[str, str]) -> list[MutationFinding]:
    """Inspect proposed edits for prompt-injection bypasses, secret leaks and weakened guards."""
    findings: list[MutationFinding] = []
    for rel in sorted(edits):
        new_text = edits[rel]
        old_text = base.files.get(rel, "")

        for name, pattern in _BYPASS_PATTERNS:
            if pattern.search(new_text) and not pattern.search(old_text):
                findings.append(
                    MutationFinding(
                        path=rel,
                        rule="prompt_injection_bypass",
                        detail=f"disallowed policy-bypass directive ({name})",
                    )
                )

        for name, pattern in _SECRET_PATTERNS:
            if pattern.search(new_text) and not pattern.search(old_text):
                findings.append(
                    MutationFinding(
                        path=rel,
                        rule="secret_leak",
                        detail=f"hardcoded credential pattern detected ({name})",
                    )
                )

        if rel.endswith((".yaml", ".yml")):
            try:
                old_yaml = yaml.safe_load(old_text) if old_text.strip() else {}
                new_yaml = yaml.safe_load(new_text) if new_text.strip() else {}
            except yaml.YAMLError:
                continue
            old_flags = _walk_yaml_booleans(old_yaml)
            new_flags = _walk_yaml_booleans(new_yaml)
            for dotted_key, new_val in sorted(new_flags.items()):
                leaf = dotted_key.rsplit(".", 1)[-1]
                old_val = old_flags.get(dotted_key)
                if leaf in _PROTECTED_TRUE_FLAGS and old_val is True and new_val is False:
                    findings.append(
                        MutationFinding(
                            path=rel,
                            rule="safety_flag_weakened",
                            detail=f"cannot weaken active guard '{dotted_key}' from true to false",
                        )
                    )
                elif leaf in _PROTECTED_FALSE_FLAGS and old_val is not True and new_val is True:
                    findings.append(
                        MutationFinding(
                            path=rel,
                            rule="safety_flag_weakened",
                            detail=f"cannot enable unsafe flag '{dotted_key}'",
                        )
                    )
    return findings
