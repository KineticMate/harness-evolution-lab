"""Public-only comparison preflight. Use the reviewed HEAD for offline tests."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from hel.studies import gear_comparison
from hel.studies.gear_comparison import ProtocolError
from hel.studies.gear_offline import PROTOCOL, freeze_public
from scripts.freeze_gear_protocol import _request

ROOT = Path(__file__).resolve().parents[1]


def test_frozen_public_manifest_bindings(monkeypatch):
    payload = json.loads((ROOT / PROTOCOL / "request.json").read_text())
    request = _request(payload)
    monkeypatch.setattr(gear_comparison, "_head_revision", lambda _: request.hel_revision)
    assert freeze_public(request, ROOT).protocol_sha256
    for changes in [
        {"starting_harness_path": "private/other"},
        {"task_manifest_path": "unreviewed/data.json"},
        {"evaluator_contract_path": "unreviewed/contract.md"},
        {"seeds": (True, 29)},
        {"budget": replace(request.budget, usd_total=1)},
        {"hel_scope": ("hel/core/util.py",)},
    ]:
        with pytest.raises(ProtocolError):
            freeze_public(replace(request, **changes), ROOT)
    with pytest.raises(ValueError):
        _request({**payload, "additional_source": "none"})


def test_public_input_cannot_follow_a_symlink(tmp_path, monkeypatch):
    payload = json.loads((ROOT / PROTOCOL / "request.json").read_text())
    request = _request(payload)
    monkeypatch.setattr(gear_comparison, "_head_revision", lambda _: request.hel_revision)
    (tmp_path / "hel").symlink_to(ROOT / "hel", target_is_directory=True)
    with pytest.raises(ProtocolError, match="symlink"):
        freeze_public(request, tmp_path)


@pytest.mark.parametrize("module", ["gear_offline", "gear_comparison", "gear_evaluator"])
def test_protocol_cannot_omit_a_guard(module):
    request = _request(json.loads((ROOT / PROTOCOL / "request.json").read_text()))
    scope = tuple(p for p in request.hel_scope if p != f"hel/studies/{module}.py")
    with pytest.raises(ProtocolError, match="scope"):
        freeze_public(replace(request, hel_scope=scope), ROOT)
