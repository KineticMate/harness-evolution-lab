"""Built-in adapters. Importing this package registers them."""

from collections.abc import Callable

from hel.adapters.orders.agent import OrdersAdapter
from hel.adapters.orders.proposer import SURFACE_GUIDE as ORDERS_GUIDE
from hel.adapters.orders.proposer import HeuristicOrdersProposer
from hel.adapters.orders_llm.agent import SURFACE_GUIDE as ORDERS_LLM_GUIDE
from hel.adapters.orders_llm.agent import OrdersLLMAdapter
from hel.adapters.search.agent import SearchAdapter
from hel.adapters.search.proposer import SURFACE_GUIDE, HeuristicSearchProposer
from hel.adapters.search_llm.agent import SURFACE_GUIDE as LLM_AGENT_GUIDE
from hel.adapters.search_llm.agent import SearchLLMAdapter
from hel.adapters.tau_retail.agent import SURFACE_GUIDE as TAU_RETAIL_GUIDE
from hel.adapters.tau_retail.agent import TauRetailSDKAdapter
from hel.core.adapter import register
from hel.evolution.llm_proposer import LLMProposer, OPROProposer
from hel.evolution.proposer import Proposer
from hel.evolution.search_proposer import EvidenceRankedSearchProposer

register(SearchAdapter())
register(SearchLLMAdapter())
register(OrdersAdapter())
register(OrdersLLMAdapter())
register(TauRetailSDKAdapter())

# (adapter id, proposer name) -> factory
PROPOSERS: dict[tuple[str, str], Callable[[], Proposer]] = {
    ("search", "evidence-ranked"): EvidenceRankedSearchProposer,
    ("search", "heuristic"): HeuristicSearchProposer,
    ("search", "llm"): lambda: LLMProposer(SURFACE_GUIDE),
    ("search-llm", "opro"): lambda: OPROProposer(LLM_AGENT_GUIDE),
    ("search-llm", "llm"): lambda: LLMProposer(LLM_AGENT_GUIDE),
    ("orders", "heuristic"): HeuristicOrdersProposer,
    ("orders", "llm"): lambda: LLMProposer(ORDERS_GUIDE),
    ("orders-llm", "opro"): lambda: OPROProposer(ORDERS_LLM_GUIDE),
    ("orders-llm", "llm"): lambda: LLMProposer(ORDERS_LLM_GUIDE),
    ("tau-retail-sdk", "opro"): lambda: OPROProposer(TAU_RETAIL_GUIDE),
    ("tau-retail-sdk", "llm"): lambda: LLMProposer(TAU_RETAIL_GUIDE),
}
