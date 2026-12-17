"""Fail-closed local vault for independently authored P12 fresh families.

This is deliberately separate from HEL's existing sealed datasets.  It accepts
only a reviewed fresh-family envelope, exposes aggregate query results, and
counts every started query (including failures) against a small SQLite ledger.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from hel.core.util import canonical_json, sha256_text, write_json


class VaultError(ValueError):
    pass


_AGGREGATES = {"count", "passed", "failed"}


def create_vault(root: Path, *, max_queries: int) -> None:
    if root.exists() or type(max_queries) is not int or max_queries < 1:
        raise VaultError("vault destination must be new with a positive query limit")
    root.mkdir(parents=True, mode=0o700)
    write_json(root / "manifest.json", {"schema": "challenge-vault-v1", "max_queries": max_queries})
    with sqlite3.connect(root / "ledger.sqlite") as db:
        db.execute("CREATE TABLE queries (id INTEGER PRIMARY KEY, status TEXT NOT NULL)")
        db.execute("CREATE TABLE policy (quota INTEGER NOT NULL, digest TEXT)")
        db.execute("INSERT INTO policy VALUES (?,NULL)", (max_queries,))


def _manifest(root: Path) -> dict[str, Any]:
    try:
        value = json.loads((root / "manifest.json").read_text())
        if (
            not isinstance(value, dict)
            or value.get("schema") != "challenge-vault-v1"
            or type(value.get("max_queries")) is not int
        ):
            raise VaultError("invalid vault")
        return cast(dict[str, Any], value)
    except (OSError, json.JSONDecodeError) as exc:
        raise VaultError("invalid vault") from exc


def store_fresh_family(root: Path, envelope: dict[str, Any]) -> str:
    """Store a checksummed independent-family envelope once, after role review."""

    manifest = _manifest(root)
    if manifest.get("schema") != "challenge-vault-v1" or (root / "family.json").exists():
        raise VaultError("vault is not writable")
    if (
        envelope.get("origin") != "independently_authored_fresh"
        or envelope.get("split") != "sealed"
    ):
        raise VaultError("only independently authored sealed fresh families are accepted")
    roles = envelope.get("roles")
    if (
        not isinstance(roles, dict)
        or not isinstance(roles.get("author"), str)
        or not isinstance(roles.get("reviewer"), str)
    ):
        raise VaultError("author and reviewer roles are required")
    if (
        not roles["author"].strip()
        or not roles["reviewer"].strip()
        or roles["author"].strip().casefold() == roles["reviewer"].strip().casefold()
    ):
        raise VaultError("author and reviewer must be separate")
    rendered = canonical_json(envelope).lower()
    if "source_split" in rendered or '"dev"' in rendered:
        raise VaultError("DEV-derived input is forbidden")
    families = envelope.get("families")
    if (
        not isinstance(families, list)
        or not families
        or any(
            not isinstance(row, dict)
            or not isinstance(row.get("id"), str)
            or not row["id"].strip()
            or not isinstance(row.get("prompt"), str)
            or not row["prompt"].strip()
            or row["id"].startswith("challenge_seed_")
            or "source_seed_id" in row
            for row in families
        )
        or len({row["id"] for row in families}) != len(families)
    ):
        raise VaultError("Expected distinct independently authored families")
    checksum = sha256_text(canonical_json(envelope))
    with (root / "family.json").open("x", encoding="utf-8") as file:
        json.dump({"checksum": checksum, "envelope": envelope}, file)
    with sqlite3.connect(root / "ledger.sqlite") as db:
        if db.execute("UPDATE policy SET digest=? WHERE digest IS NULL", (checksum,)).rowcount != 1:
            raise VaultError("vault already initialized")
    return checksum


def query_aggregates(
    root: Path, runner: Callable[[dict[str, Any]], dict[str, int]]
) -> dict[str, int]:
    """Run one trusted aggregate query. A failed runner still consumes the quota."""

    manifest = _manifest(root)
    try:
        stored = json.loads((root / "family.json").read_text())
        envelope = stored["envelope"]
        if stored.get("checksum") != sha256_text(canonical_json(envelope)):
            raise VaultError("sealed family checksum mismatch")
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise VaultError("sealed family is unavailable") from exc
    with sqlite3.connect(root / "ledger.sqlite", timeout=5, isolation_level=None) as db:
        db.execute("BEGIN IMMEDIATE")
        quota, digest = db.execute("SELECT quota,digest FROM policy").fetchone()
        if quota != manifest["max_queries"] or digest != stored["checksum"]:
            db.execute("ROLLBACK")
            raise VaultError("vault policy or sealed checksum changed")
        used = db.execute("SELECT COUNT(*) FROM queries").fetchone()[0]
        if used >= manifest.get("max_queries", 0):
            db.execute("ROLLBACK")
            raise VaultError("sealed query limit exhausted")
        query_id = db.execute("INSERT INTO queries(status) VALUES ('started')").lastrowid
        db.execute("COMMIT")
    try:
        n = len(envelope["families"])
        result = runner(envelope)
        if (
            not isinstance(result, dict)
            or set(result) - _AGGREGATES
            or not result
            or any(type(value) is not int or not 0 <= value <= n for value in result.values())
            or result.get("count") != n
            or (
                "passed" in result
                and "failed" in result
                and result["passed"] + result["failed"] != n
            )
        ):
            raise VaultError("runner returned non-aggregate data")
    except Exception:
        with sqlite3.connect(root / "ledger.sqlite") as db:
            db.execute("UPDATE queries SET status='failed' WHERE id=?", (query_id,))
        raise VaultError("trusted aggregate evaluation failed") from None
    with sqlite3.connect(root / "ledger.sqlite") as db:
        db.execute("UPDATE queries SET status='ok' WHERE id=?", (query_id,))
    return dict(result)
