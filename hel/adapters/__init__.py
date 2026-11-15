"""Built-in adapters. Importing this package registers them."""

from collections.abc import Callable

from hel.adapters.search.agent import SearchAdapter
from hel.adapters.search.proposer import HeuristicSearchProposer
from hel.core.adapter import register
from hel.evolution.proposer import Proposer

register(SearchAdapter())

# (adapter id, proposer name) -> factory
PROPOSERS: dict[tuple[str, str], Callable[[], Proposer]] = {
    ("search", "heuristic"): HeuristicSearchProposer,
}
