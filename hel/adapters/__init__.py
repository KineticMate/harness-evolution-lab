"""Built-in adapters. Importing this package registers them."""

from collections.abc import Callable

from hel.adapters.search.agent import SearchAdapter
from hel.adapters.search.proposer import SURFACE_GUIDE, HeuristicSearchProposer
from hel.core.adapter import register
from hel.evolution.llm_proposer import LLMProposer
from hel.evolution.proposer import Proposer

register(SearchAdapter())

# (adapter id, proposer name) -> factory
PROPOSERS: dict[tuple[str, str], Callable[[], Proposer]] = {
    ("search", "heuristic"): HeuristicSearchProposer,
    ("search", "llm"): lambda: LLMProposer(SURFACE_GUIDE),
}
