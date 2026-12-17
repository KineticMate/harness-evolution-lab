# P9.3 · Isolated payment tool change and restoration

On 2026-12-16 the owner approved a local executable tool experiment and rollback.
The scope is limited to this helper, these two source changes and the synthetic
payment fixtures. Default admission for general proposals stays closed.
The [Docker checks](p9-runner.md) ran again. A separate agent checked the
source pins and local image identities before execution. No external payment
system, model API, production configuration or deployment was involved.

## Method

The host extracts the actual body of `reconcile_payment` from
`hel/control/tool_sandbox.py` and checks its SHA-256. A fresh private directory
contains a read-only parent file outside the mount. The controller creates
`tools/payment_reconciliation.py` in a disposable copy, applies one typed
replacement at a time by atomic rename, and mounts the copy read-only. No
checkout, credentials, answers or verifier are mounted into the tool container.

Each run uses isolated Python with bytecode writes and site initialization
disabled. The pinned launcher substitutes simple containers for the Pydantic
input and output classes. The host already validated inputs. The guest runs
the actual function body. Only canonical output is accepted. A second,
independent container sees only inputs and observed answers. Its known-answer
checker must agree with the host's reference comparison. Each candidate gets
two fresh executions over the same three inputs. All containers use the
network and resource limits from P9.2. The host checks container removal and
rejects new mounted paths, writable input files and changed contents. The write count
covers the mounted workspace. It does not instrument every kernel operation.

In a `finally` block the host checks the original file, restores its exact bytes
over the active copy and runs the restored tool and verifier again. Any change
to the parent hash or output fails the trial. A failed trial produces no
successful report. The temporary directory is removed at exit.

## Results

| Variant | Matched cases on each replay | Independent verdict | Restored |
|---|---:|---|---|
| One loop to validate and accumulate captures | 3/3 twice | REVIEW_ONLY | Parent digest and all outputs matched |
| Negative control using the last capture as excess | 2/3 twice | REJECTED | Parent digest and all outputs matched |

The control incorrectly reported 5,000 cents of excess on two payments of
5,000 cents for a 10,000-cent order. Both variants handled the tested duplicate
and missing-data inputs. No unexpected mounted writes occurred. Two complete
runs yielded byte-identical [receipts](p9-trial-v1.json). A later preflight
refused execution while the Docker daemon was unresponsive. After an owner-approved
Docker Desktop restart, the six integration checks passed, including a third trial
with the same receipt. All trials retained the original function. These three inputs cannot establish general correctness or
a speedup. The isolated file restoration exercises no external rollback.

## Reproduction

Use the exact two local Linux arm64 images recorded in the receipt. The
verifier came from [the P9.2 build](p9-runner.md). A different image ID
requires a new review. The script will never fetch an image. Output must be
a new file in an existing directory.

```bash
.venv/bin/pytest -q tests/test_tool_sandbox.py tests/test_tool_runner.py tests/test_tool_trial.py
out=$(mktemp -d)
.venv/bin/python scripts/run_tool_trial.py --execute-reviewed-trial --out "$out/trial.json"
cmp "$out/trial.json" docs/research/p9-trial-v1.json
HEL_P9_TRIAL=reviewed-only .venv/bin/pytest -q tests/docker_p9_trial.py
```

Offline tests simulate interrupted execution, timeout, malformed output and
file tampering. The Docker suite separately exercises timeout cleanup with
a live child. The experiment is specific to the pinned pure functions.
Arbitrary programs remain out of scope.
