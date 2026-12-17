"""Data-only skill package and deterministic selection checks."""

from __future__ import annotations

from dataclasses import replace

import pytest

from hel.runtime.context import ContextBudget, ContextItem
from hel.runtime.skills import (
    SelectionRequest,
    SelectionStatus,
    SkillContractError,
    SkillManifest,
    SkillPackage,
    SkillRegistry,
    SkillSelector,
)


def package(
    skill_id: str,
    *,
    version: str = "1",
    trigger: str = "orders",
    capability: str = "orders.read",
    contract: str = "reply",
    priority: int = 0,
    instructions: str = "Read state before drafting a response.",
) -> SkillPackage:
    return SkillPackage(
        SkillManifest(
            skill_id,
            version,
            "fixture purpose",
            frozenset({trigger}),
            ("task",),
            frozenset({capability}),
            "task context",
            contract,
            ("tests/test_runtime_skills.py",),
            "fixture-author",
            "fixture://source",
            True,
            priority,
        ),
        instructions,
    )


def request(
    *, capabilities: frozenset[str] = frozenset({"orders.read"}), budget: int = 2000
) -> SelectionRequest:
    return SelectionRequest(frozenset({"orders"}), capabilities, ContextBudget(budget))


def test_registry_identity_digest_and_unknown_version_are_stable() -> None:
    first = package("read")
    registry = SkillRegistry((first,))
    assert registry.get("read", "1") is first
    assert registry.manifest() == SkillRegistry((first,)).manifest()
    assert first.digest == package("read").digest
    with pytest.raises(SkillContractError, match="unknown"):
        registry.get("read", "2")
    with pytest.raises(SkillContractError, match="duplicate"):
        SkillRegistry((first, first))


def test_packages_are_instruction_data_without_executable_slots() -> None:
    skill = package("read")
    assert set(skill.to_dict()) == {"manifest", "instructions"}
    assert "def " not in skill.instructions
    with pytest.raises(SkillContractError, match="instructions"):
        SkillPackage(skill.manifest, "")


def test_equivalent_inputs_select_stably_and_assemble_context() -> None:
    low = package("low", priority=1, contract="low")
    high = package("high", priority=3, contract="high")
    selector = SkillSelector(SkillRegistry((low, high)))
    first = selector.select(request())
    second = selector.select(request())
    assert first.status is SelectionStatus.SELECTED
    assert [item.manifest.skill_id for item in first.packages] == ["high", "low"]
    assert first.skill_digests == second.skill_digests
    window = first.assemble_context((ContextItem("task", "handle order", "fixture", "trusted"),))
    assert [item.item_id for item in window.trusted] == ["task", "skill:high@1", "skill:low@1"]
    assert first.registry_sha256


def test_unavailable_capability_and_conflicting_contract_abstain() -> None:
    protected = SkillSelector(SkillRegistry((package("write", capability="orders.write"),)))
    assert protected.select(request()).reason == "capability_denied"
    left = package("left", contract="decision")
    right = package("right", contract="decision")
    result = SkillSelector(SkillRegistry((left, right))).select(request())
    assert result.status is SelectionStatus.ABSTAINED
    assert result.reason == "output_contract_conflict"


def test_over_budget_or_absent_signals_abstain_without_partial_selection() -> None:
    long = package("long", instructions="x" * 1000)
    result = SkillSelector(SkillRegistry((long,))).select(request(budget=20))
    assert result.status is SelectionStatus.ABSTAINED
    assert result.reason == "context_budget_exhausted"
    no_match = SkillSelector(SkillRegistry((package("read", trigger="payments"),))).select(
        request()
    )
    assert no_match.reason == "no_matching_skill"


def test_required_context_counts_before_a_skill_is_selected() -> None:
    fixed = ContextItem("policy", "p" * 400, "fixture", "trusted")
    selected = SkillSelector(SkillRegistry((package("read", instructions="s" * 400),))).select(
        SelectionRequest(
            frozenset({"orders"}),
            frozenset({"orders.read"}),
            ContextBudget(700),
            required_context=(fixed,),
        )
    )
    assert selected.status is SelectionStatus.ABSTAINED
    assert selected.reason == "context_budget_exhausted"


def test_manifest_validation_rejects_missing_capability_or_invalid_version() -> None:
    with pytest.raises(SkillContractError, match="triggers"):
        SkillManifest(
            "id",
            "1",
            "purpose",
            frozenset(),
            ("task",),
            frozenset(),
            "context",
            "out",
            ("tests/test.py",),
            "a",
            "p",
            True,
        )
    with pytest.raises(SkillContractError, match="inputs"):
        SkillManifest(
            "id",
            "1",
            "purpose",
            frozenset({"x"}),
            (),
            frozenset(),
            "context",
            "out",
            ("tests/test.py",),
            "a",
            "p",
            True,
        )


def test_registry_rejects_unreviewed_packages() -> None:
    unreviewed = package("draft")
    manifest = replace(unreviewed.manifest, reviewed=False)
    with pytest.raises(SkillContractError, match="reviewed"):
        SkillRegistry((SkillPackage(manifest, unreviewed.instructions),))
