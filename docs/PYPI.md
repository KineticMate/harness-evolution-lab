# Harness Evolution Lab

Harness Evolution Lab evaluates changes to an AI agent's instructions, tool descriptions and context. It records actions, checks state in simulated services and compares candidates on matched tasks.

## Install and try it

Use Python 3.11 or newer on macOS or Linux. The demo needs no API key or Docker.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install harness-evolution-lab
hel demo
hel demo tickets
```

The offline planner selects G2 and keeps the baseline (`NO_CHANGE`). It avoids seven unsafe attempts but completes no additional tickets. The second demo replays two delivery faults. Neither demo calls a model.

For a one-off run with uv, use this command.

```bash
uvx --from harness-evolution-lab hel demo
```

After installing the CLI, create an editable lab in a new or empty directory.

```bash
hel init my-hel-lab
cd my-hel-lab
hel eval smoke
```

## Check your own agent

`hel check` runs the last commit and the current files of your agent on your own tasks and says `BETTER`, `WORSE` or `NOT ENOUGH EVIDENCE`. It is a preview. The [guide](https://github.com/KineticMate/harness-evolution-lab/blob/main/docs/check.md) starts with an offline example. [Tell us what happened](https://github.com/KineticMate/harness-evolution-lab/issues/new?template=hel-check.yml) when you try it.

## MCP server

```bash
uvx --from "harness-evolution-lab[mcp]" hel-mcp --root ~/hel-lab
```

The server seeds an empty root with the public example lab. It exposes development and selection work. Sealed evaluation, approval, promotion and rollback remain operator steps.

## Evidence and limits

On an archived Claude Haiku 5.5 evaluation against a simulated order service, the revised harness scored 100% and the baseline 71.1% over 105 tasks. A separate 30-task policy-only pilot scored 96.7%, versus 100% for the revised harness. That pilot does not identify a causal share of the sealed result.

The package can verify public offline records. It cannot authenticate original provider responses, reproduce production traffic or establish superiority to an expert-written harness.

Read the [repository](https://github.com/KineticMate/harness-evolution-lab), [evidence index](https://github.com/KineticMate/harness-evolution-lab/blob/main/evidence.json), [research records](https://github.com/KineticMate/harness-evolution-lab/tree/main/docs/research) and [license](https://github.com/KineticMate/harness-evolution-lab/blob/main/LICENSE).

Copyright 2026 Mateusz Kin. Licensed under Apache-2.0.
