"""Shared fixtures: an isolated lab (repo copy, artifacts, sealed dir) per session."""

from __future__ import annotations

import os
import shutil
import signal
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
BASELINE = REPO / "tests" / "fixtures" / "search-agent-v0.1.0"
ORDERS_BASELINE = REPO / "tests" / "fixtures" / "orders-agent-v0.1.0"
ORDERS_LLM_BASELINE = REPO / "tests" / "fixtures" / "orders-llm-agent-v0.1.0"
TAU_RETAIL_BASELINE = REPO / "tests" / "fixtures" / "tau-retail-agent-v0.1.0"


@pytest.fixture(scope="session", autouse=True)
def lab(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("lab")
    # Tests start from a pinned baseline harness, not the live champion, so that
    # promoting a release never changes what the suite measures.
    shutil.copytree(REPO / "control", root / "control")
    shutil.copytree(BASELINE, root / "harnesses" / "search-agent")
    shutil.copytree(ORDERS_BASELINE, root / "harnesses" / "orders-agent")
    shutil.copytree(ORDERS_LLM_BASELINE, root / "harnesses" / "orders-llm-agent")
    shutil.copytree(TAU_RETAIL_BASELINE, root / "harnesses" / "tau-retail-agent")
    shutil.copytree(
        REPO / "harnesses" / "search-llm-agent", root / "harnesses" / "search-llm-agent"
    )
    os.environ["HEL_ROOT"] = str(root)
    os.environ["HEL_ARTIFACTS"] = str(root / "artifacts")
    os.environ["HEL_SEALED_DIR"] = str(root / "sealed-store")
    os.environ.pop("HEL_TRUSTED_RELEASE_RUNNER", None)

    from hel.adapters.orders import scenarios, scenarios_v2, scenarios_v3
    from hel.adapters.search import dataset_builder, dataset_v2
    from hel.adapters.tau_retail import dataset as tau_retail
    from hel.evaluation.datasets import write_dataset

    for module in (dataset_builder, dataset_v2, scenarios, scenarios_v2, scenarios_v3, tau_retail):
        catalog, splits = module.build()
        write_dataset(module.DATASET_ID, module.DATASET_VERSION, catalog, splits)
    return root


@pytest.fixture(autouse=True)
def no_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never call the provider: the real model client factories raise.

    ``orders_llm`` imports the factory by name, so it is patched in both modules. A test
    that needs a model installs a fake ``model_fn`` on the adapter instead.
    """
    import hel.adapters.orders_llm.agent as orders_llm_agent
    import hel.adapters.search_llm.agent as search_llm_agent
    import hel.adapters.tau_retail.agent as tau_retail_agent

    def forbidden() -> None:
        raise RuntimeError("tests must not call the provider; install a fake model_fn")

    for module in (orders_llm_agent, search_llm_agent):
        monkeypatch.setattr(module, "_anthropic_model_fn", forbidden)
    # The Agent SDK agent starts Claude Code; tests install a scripted agent_fn instead.
    monkeypatch.setattr(tau_retail_agent, "_sdk_agent_fn", forbidden)


@pytest.fixture(autouse=True)
def no_outer_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    """A git hook of the developer sets these, and then every git of a test would write to the
    developer's own repository."""
    from hel.check.copies import REPOSITORY_VARIABLES

    for name in REPOSITORY_VARIABLES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def harness_dir(lab: Path) -> Path:
    return lab / "harnesses" / "search-agent"


@pytest.fixture()
def harness(harness_dir: Path):
    from hel.core.harness import load_harness

    return load_harness(harness_dir)


@pytest.fixture(scope="session")
def dev(lab: Path):
    from hel.evaluation.datasets import load_dataset

    return load_dataset("search-v1", "dev")


@pytest.fixture(scope="session")
def selection(lab: Path):
    from hel.evaluation.datasets import load_dataset

    return load_dataset("search-v1", "selection")


@pytest.fixture()
def variant(harness_dir: Path, tmp_path: Path):
    """Factory: copy the baseline harness and overwrite some files."""
    from hel.core.harness import load_harness

    def make(edits: dict[str, str]):
        target = tmp_path / f"variant-{len(list(tmp_path.iterdir()))}"
        shutil.copytree(harness_dir, target)
        for rel, text in edits.items():
            (target / rel).write_text(text)
        return load_harness(target)

    return make


@pytest.fixture()
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Factory: a repository with a scripted agent, as the current folder. See check_project."""
    from check_project import disk_usage, make_project

    monkeypatch.setattr(shutil, "disk_usage", disk_usage)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("AGENT_LOG", str(tmp_path / "agent.log"))
    # The developer's own settings, such as signed commits, must not reach the test repository.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    # A shell starts a job in the background, such as these tests, with SIGINT ignored.
    signal.signal(signal.SIGINT, signal.default_int_handler)

    def make(old: dict[str, str], new: dict[str, str], *, folder: str = "project", **options):
        made = make_project(tmp_path / folder, old, new, **options)
        monkeypatch.chdir(made.root)
        return made

    return make


@pytest.fixture()
def seconds(monkeypatch: pytest.MonkeyPatch) -> dict[str, float]:
    """In place of the measured response times of each version, because a slow computer can add the
    warning about them to any check."""
    from dataclasses import replace

    from hel.check.store import Store

    times = {"old": 0.1, "new": 0.1}
    save = Store.save
    monkeypatch.setattr(
        Store, "save", lambda store, run: replace(save(store, run), seconds=times[run.version])
    )
    return times
