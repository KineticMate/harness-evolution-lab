# Working with HEL

Start with [the repository map](llms.txt), then read [the evidence](evidence.json).
Use [the glossary](GLOSSARY.md) for HEL terms. All paths below start at the repository root.

## Verify a claim

With Python 3.11+ and the standard library, run these offline checks.

```sh
python3 scripts/evidence.py --check
python3 docs/research/bfcl/check.py
```

The first checks the JSON against its archived public summaries, including the orders
studies, the helpdesk simulation and BFCL grades. The second validates paired BFCL
observations and recomputes adjusted comparisons. Neither check can authenticate,
regrade or recover the original provider responses.

Read the study limits before summarizing a result. Orders v1 and v2 are live-model
evaluations on a synthetic order-service twin. The policy-only pilot compares the
written rules with the full harness on a separate selection sample. BFCL grades proposed calls and
arguments without executing tools. The helpdesk demo has a scripted planner and no
model calls.

After [installation](README.md#quickstart), `hel demo` reruns the scripted helpdesk
simulation and checks it against the archive. `hel demo tickets` replays two separate
delivery faults. A successful HTTP response alone does not establish a write.

## Change the code

Install development dependencies with `python -m pip install -e '.[dev]'` in a virtual
environment. Run `ruff check .`, `ruff format --check .`, `mypy hel` and `pytest -q`.
After an intentional change to a public record, regenerate the summary with
`python3 scripts/evidence.py --write` and review the diff against the linked study
notes.
Keep sealed tasks out of tuning and public reports. Live model runs can incur charges.
