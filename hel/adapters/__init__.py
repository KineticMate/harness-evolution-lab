"""Built-in adapters. Importing this package registers them."""

from collections.abc import Callable

from hel.adapters.dbt_duckdb_adapter import (
    SURFACE_GUIDE as DBT_DUCKDB_GUIDE,
)
from hel.adapters.dbt_duckdb_adapter import DbtDuckDBAdapter
from hel.adapters.orders.agent import OrdersAdapter
from hel.adapters.orders.proposer import SURFACE_GUIDE as ORDERS_GUIDE
from hel.adapters.orders.proposer import HeuristicOrdersProposer
from hel.adapters.orders_llm.agent import SURFACE_GUIDE as ORDERS_LLM_GUIDE
from hel.adapters.orders_llm.agent import OrdersLLMAdapter
from hel.adapters.pydantic_ai_bridge import (
    HeuristicPydanticAIProposer,
    PydanticAIHelpdeskAdapter,
)
from hel.adapters.runtime_bridge import HelpdeskRuntimeAdapter
from hel.adapters.search.agent import SearchAdapter
from hel.adapters.search.proposer import SURFACE_GUIDE, HeuristicSearchProposer
from hel.adapters.search_llm.agent import SURFACE_GUIDE as LLM_AGENT_GUIDE
from hel.adapters.search_llm.agent import SearchLLMAdapter
from hel.adapters.tau_retail.agent import SURFACE_GUIDE as TAU_RETAIL_GUIDE
from hel.adapters.tau_retail.agent import TauRetailSDKAdapter
from hel.core.adapter import register
from hel.evolution.llm_proposer import PRICES as LLM_PRICES
from hel.evolution.llm_proposer import LLMProposer, OPROProposer, PydanticAIProposer
from hel.evolution.proposer import Proposer
from hel.evolution.search_proposer import EvidenceRankedSearchProposer

register(SearchAdapter())
register(SearchLLMAdapter())
register(OrdersAdapter())
register(OrdersLLMAdapter())
register(HelpdeskRuntimeAdapter())
register(PydanticAIHelpdeskAdapter())
register(TauRetailSDKAdapter())
register(DbtDuckDBAdapter())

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
    ("pydantic-ai-helpdesk", "heuristic"): HeuristicPydanticAIProposer,
    ("dbt-duckdb-pydantic", "pydantic-ai"): lambda: PydanticAIProposer(DBT_DUCKDB_GUIDE),
    ("tau-retail-sdk", "opro"): lambda: OPROProposer(TAU_RETAIL_GUIDE),
    ("tau-retail-sdk", "llm"): lambda: LLMProposer(TAU_RETAIL_GUIDE),
}


def build_proposer(adapter: str, name: str, *, model: str | None = None) -> Proposer:
    """Instantiate a registered proposer, optionally overriding the LLM model id."""
    try:
        proposer = PROPOSERS[(adapter, name)]()
    except KeyError:
        known = sorted(n for a, n in PROPOSERS if a == adapter)
        raise ValueError(f"unknown proposer {name!r} for {adapter}; known: {known}") from None
    if model is None:
        return proposer
    if not isinstance(proposer, LLMProposer):
        raise ValueError(f"--proposer-model is only supported for llm/opro proposers, not {name!r}")
    if model not in LLM_PRICES:
        known_models = ", ".join(sorted(LLM_PRICES))
        raise ValueError(f"unknown proposer model {model!r}; priced models: {known_models}")
    return type(proposer)(proposer.surface_guide, model=model)
