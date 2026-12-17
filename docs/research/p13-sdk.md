# P13.1 SDK surface

The supported consumer entry point is `hel.sdk`. It is local-first: no provider
credentials, network calls or packaged private datasets are required for its
deterministic fixtures.

```bash
.venv/bin/python examples/sdk_offline.py
.venv/bin/pytest -q tests/test_sdk.py
```

The public API exposes typed evaluation and replay requests/results, run records,
traces, model-usage totals, adapter capabilities, evaluator versions (`world_state_v1`
and optional `payment-joint-v3`), reporting and recipe-backed evolution.
`CapabilityError` is raised before a replay mode that an adapter cannot support.
`event` replay uses only the cassette; `fork` additionally requires a stateful
recorded world. SDK evaluation, reporting and evolution refuse model-backed built-ins;
an external adapter must explicitly declare `local_only=True` and `deterministic=True`.

Compatibility policy: `SDK_VERSION` uses major-version compatibility. New optional
fields are additive; renamed or removed public fields require a new major version.
Only `hel.sdk` is supported for external imports. Adapters remain responsible for
fixture checksums, static harness validation and simulated-world safety.

The example evaluates, event-replays and reports the deterministic search fixture.
`evolve(harness, dev, selection, recipe_id)` is also available for compatible
built-in recipes; it retains the existing gate, split isolation and budget rules.

## Clean wheel and migration smoke test

Run `.venv/bin/python scripts/verify_sdk_wheel.py` with uv and the dependency
wheels cached. The script builds a wheel, checks its file list, installs
in a new environment outside the checkout, and runs two isolated examples
with a minimal environment. Temporary files are discarded. No package is
published. To retain an external starter, run the installed interpreter
on `examples/sdk_adapter.py` with a **new** project directory as its argument.
It writes a read-only manifest, an index and two synthetic DEV tasks, uses
the built-in ranked retrieval scorer and replays both tasks.

The separate `examples/sdk_offline.py` example uses the provided deterministic
search harness. CLI and SDK agreed on all 117 DEV summary metrics. Both rounds
completed, replay passed and the final SELECTION delta was +20 pp on 2026-12-16.
Do not attribute that improvement to the two-task adapter or a live model.
External adapters are trusted Python code and must declare deterministic local
operation. Automatic evolution still requires a registered compatible proposer.
Harbor support is limited to the separate trusted hello-hitch smoke bridge.

Migrate consumers from internal imports to `from hel.sdk import evaluate,
EvaluationRequest`, then use `evaluate(harness, EvaluationRequest(dataset_id=
"search-v1", split="dev"))`. Use `result.runs` and `result.summary` in place
of depending on internal runner objects.

### Distribution checks

- The wheel check allows HEL Python modules, metadata, the Harbor shell fixture
  and the documented public tau-bench assets with their MIT license and source.
  Pilot archives, credentials, generated datasets and private holdouts stay outside.
- HEL is Apache-2.0. This test used Python 3.11.15, Pydantic 2.14.4 and PyYAML
  6.0.5. The package specifies lower bounds. These versions are an observed
  installation, not a dependency lock.
- Before a release, review the dependency lock and license notices, test the
  supported interpreter matrix, verify archive exclusions again and obtain
  separate publication approval. No upload or live execution is part of the smoke test.
