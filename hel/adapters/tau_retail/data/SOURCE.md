# Source of this data

Retail domain of tau-bench, <https://github.com/sierra-research/tau-bench>, commit
`59a200c6d575d595120f1cb70fea53cef0632f6b`, MIT license (`LICENSE` in this folder,
copyright 2024 Sierra).

| File | Taken from | Change |
|---|---|---|
| `users.json.gz`, `orders.json.gz`, `products.json.gz` | `tau_bench/envs/retail/data/*.json` | re-serialised with sorted keys, gzip |
| `tasks_test.json.gz`, `tasks_train.json.gz` | `tau_bench/envs/retail/tasks_test.py`, `tasks_train.py` | the `Task(...)` and `Action(...)` literals converted to JSON by parsing the files with `ast` (nothing was executed) |
| `tool_infos.json` | `get_info()` of each file in `tau_bench/envs/retail/tools/` | the returned literal, read with `ast` |

The agent policy (`wiki.md`) is the starting point of
`harnesses/tau-retail-agent/prompts/policy.md`. The tools are re-implemented in
`hel/adapters/tau_retail/domain.py` from the semantics of the tau-bench tool code.
