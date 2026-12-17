"""Recipe resolution is trusted data and stays separate from release controls."""

from __future__ import annotations

from dataclasses import asdict

import pytest

from hel.cli import _proposer, main
from hel.control.policy import load_gate
from hel.core.util import read_json
from hel.evolution.recipes import Recipe, get_recipe, resolve_recipe
from hel.evolution.round import evolve, run_round
from hel.evolution.screening import Screening


def test_registry_is_versioned_and_rejects_unknown_recipe():
    assert get_recipe("default-v1").screening == Screening()
    assert get_recipe("staged-v1").screening.strategy == "staged"
    with pytest.raises(ValueError, match="unknown recipe"):
        get_recipe("dynamic-import-v1")


def test_opro_requires_budget_before_proposer_creation():
    calls = []

    def factory(adapter: str, name: str):
        calls.append((adapter, name))
        raise AssertionError("factory must not run")

    with pytest.raises(ValueError, match="requires --budget-usd"):
        resolve_recipe("opro-v1", "orders-llm", factory, budget_usd=None)
    assert not calls


def test_recipe_resolution_binds_the_actual_adapter_and_proposer():
    proposer, recipe = resolve_recipe("default-v1", "search", _proposer, budget_usd=None)
    assert recipe.adapter == "search"
    assert recipe.proposer_name == proposer.name
    assert recipe.describe()["id"] == "default-v1"


def test_recipe_cannot_lie_about_round_inputs(harness, dev, selection):
    proposer, recipe = resolve_recipe("default-v1", "search", _proposer, budget_usd=None)
    with pytest.raises(ValueError, match="does not match"):
        run_round(
            harness,
            dev,
            selection,
            proposer,
            load_gate(),
            screening=Screening("random"),
            recipe=recipe,
        )


def test_named_recipe_changes_scope_and_evolution_provenance(
    harness, dev, selection, tmp_path, monkeypatch
):

    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    proposer, recipe = resolve_recipe("default-v1", "search", _proposer, budget_usd=None)
    result = evolve(
        harness,
        dev,
        selection,
        proposer,
        load_gate(),
        max_rounds=1,
        count=2,
        recipe=recipe,
    )

    summary = read_json(result.directory / "summary.json")
    assert summary["settings"]["recipe"] == recipe.describe()
    config = read_json(result.rounds[0].directory / "config.json")
    assert config["config"]["recipe"] == recipe.describe()
    assert config["experience_scope"]["recipe"] == recipe.describe()
    assert "Recipe: `default-v1`" in (result.directory / "report.md").read_text()


def test_legacy_recipe_none_keeps_old_scope_shape(harness, dev, selection):
    from hel.evolution.experience import ExperienceScope

    scope = ExperienceScope.from_run(
        harness, dev, selection, load_gate(), asdict(Screening()), 5, "heuristic-search-v1"
    )
    assert "recipe" not in scope.describe()


def test_cli_lists_recipes_and_rejects_ambiguous_flags(capsys):
    assert main(["recipes"]) == 0
    assert "default-v1" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="cannot be combined"):
        main(["evolve", "--recipe", "default-v1", "--strategy", "full"])


def test_trusted_python_composition_and_no_builtin_shadowing():
    custom = Recipe("shortlist", 1, "heuristic", Screening("predicted", 1), "One finalist")
    _, resolved = resolve_recipe(custom, "orders", _proposer, budget_usd=None)
    assert resolved.recipe.identifier == "shortlist-v1"
    with pytest.raises(ValueError, match="conflicts"):
        resolve_recipe(
            Recipe("default", 1, "heuristic", custom.screening, "bad"),
            "orders",
            _proposer,
            budget_usd=None,
        )
    with pytest.raises(ValueError, match="deterministic"):
        resolve_recipe("staged-v1", "search-llm", _proposer, budget_usd=None)
