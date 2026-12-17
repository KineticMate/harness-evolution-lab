"""Compare two orders runtimes on identical DEV scenarios without provider access."""

import argparse
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from hel.adapters.orders.agent import OrdersAdapter
from hel.adapters.orders_llm.agent import OrdersLLMAdapter
from hel.adapters.orders_llm.fake import ScriptedSupportModel
from hel.core.harness import load_harness
from hel.core.util import write_json
from hel.evaluation.conformance import runtime_report
from hel.evaluation.datasets import load_dataset

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    fixtures = Path(__file__).resolve().parents[1] / "tests/fixtures"
    data = load_dataset("orders-v1", "dev")
    scripted = OrdersLLMAdapter()
    scripted.model_fn = ScriptedSupportModel()
    with TemporaryDirectory() as store:
        os.environ["HEL_ARTIFACTS"] = store
        rows = [
            runtime_report(
                adapter, load_harness(fixtures / f"{adapter.agent_id}-agent-v0.1.0"), data
            )
            for adapter in (OrdersAdapter(), scripted)
        ]
    write_json(
        args.out,
        dict(
            dataset=data.describe(),
            task_ids=[t.id for t in data.tasks],
            runtimes=rows,
            samples_per_task=2,
            replay_per_task=1,
            scope="offline scripted conformance only; costs per first sample",
        ),
    )
    for row in rows:
        print(row["adapter"], row["successes"], "/", len(data.tasks))
