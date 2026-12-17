from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from hel.control.challenge_vault import (
    VaultError,
    create_vault,
    query_aggregates,
    store_fresh_family,
)


def envelope():
    return {
        "origin": "independently_authored_fresh",
        "split": "sealed",
        "roles": {"author": "author", "reviewer": "reviewer"},
        "families": [{"id": "fresh-1", "prompt": "synthetic private task"}],
    }


def test_vault_rejects_dev_and_exposes_only_aggregates(tmp_path):
    root = tmp_path / "vault"
    create_vault(root, max_queries=2)
    data = envelope()
    data["source_split"] = "dev"
    with pytest.raises(VaultError, match="DEV"):
        store_fresh_family(root, data)
    checksum = store_fresh_family(root, envelope())
    assert len(checksum) == 64
    assert query_aggregates(root, lambda _family: {"count": 1, "passed": 1}) == {
        "count": 1,
        "passed": 1,
    }
    with pytest.raises(VaultError, match="aggregate"):
        query_aggregates(root, lambda _family: {"prompt": 1})


def test_failed_and_concurrent_queries_consume_the_limit(tmp_path):
    root = tmp_path / "vault"
    create_vault(root, max_queries=2)
    store_fresh_family(root, envelope())
    with pytest.raises(VaultError, match="aggregate"):
        query_aggregates(root, lambda _family: (_ for _ in ()).throw(RuntimeError("failed")))
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _n: _query(root), range(2)))
    assert outcomes.count("ok") == 1
    assert outcomes.count("blocked") == 1


def _query(root):
    try:
        query_aggregates(root, lambda _family: {"count": 1})
        return "ok"
    except VaultError:
        return "blocked"


def test_vault_checks_roles_and_budget_drift(tmp_path):
    root = tmp_path / "vault"
    create_vault(root, max_queries=2)
    for name in (" ", " AUTHOR "):
        data = envelope()
        data["roles"]["reviewer"] = name
        with pytest.raises(VaultError):
            store_fresh_family(root, data)
    store_fresh_family(root, envelope())
    with pytest.raises(VaultError, match="aggregate"):
        query_aggregates(root, lambda x: {"count": 1, "passed": 23})
    (root / "manifest.json").write_text('{"schema":"challenge-vault-v1","max_queries":5}')
    with pytest.raises(VaultError, match="policy"):
        query_aggregates(root, lambda x: {"count": 1})
