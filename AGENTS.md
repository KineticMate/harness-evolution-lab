# Working with HEL

Start with [the repository map](llms.txt) or read [the evidence](evidence.json) directly.
All paths below start at the repository root.

## Verify a claim

With Python 3.11+ and the standard library, run these offline checks.

```sh
python3 scripts/evidence.py --check
python3 docs/research/bfcl/check.py
```

The first compares the JSON with the archived helpdesk summary and BFCL grades.
The second validates paired observations and recomputes adjusted comparisons.
The grades cannot authenticate or regrade the original model responses.

After [installation](README.md#quickstart), `hel demo` reruns the helpdesk simulation
and checks it against the archive. `hel demo tickets` replays two separate delivery
faults. A successful HTTP response alone does not establish a write.

## Change the code

Install development dependencies with `python -m pip install -e '.[dev]'` in a virtual
environment. Run `ruff check .`, `ruff format --check .`, `mypy hel` and `pytest -q`.
After an intentional change to the public records, regenerate the summary with
`python3 scripts/evidence.py --write` and review the diff against the study notes.
Keep sealed tasks out of tuning and public reports. Live model runs can incur charges.
