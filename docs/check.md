# Did your edit make the agent better?

You changed a prompt, a tool or some code of your agent. `hel check` runs the old and the new
version on the same tasks and gives one verdict: `BETTER`, `WORSE` or `NOT ENOUGH EVIDENCE`. HEL
starts your agent as a command, so its language and framework do not matter. HEL itself sends
nothing anywhere.

`hel check` is an unreleased preview. The package on PyPI does not have it yet, so you install it
from the repository. You need git, Python 3.11 or newer, and macOS or Linux. So far it has been
tried on macOS only.

## A first check

Install HEL:

```bash
git clone https://github.com/KineticMate/harness-evolution-lab.git
cd harness-evolution-lab
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
```

The example is the help desk of a small lamp shop. It has no model, so it works offline and costs
nothing. Copy it and commit it. The last commit is the old version:

```bash
cp -R examples/check ~/hel-example
cd ~/hel-example
git init -q
git add -A
git commit -q -m "First version"
```

This agent looks for words that it knows in the message of a customer. Your edit adds some:

```bash
cat >> rules.txt <<'EOF'
broken missing wrong -> send a new one
delivered arrived -> track the parcel
moved -> change the address
receipt -> send the invoice
locked -> reset the password
EOF
```

Did that help?

```bash
hel check
```

HEL shows its plan and asks `Start these runs? [y/N]`. Answer `y`. After about ten seconds you get
this, here without some lines:

```text
BETTER
The whole interval of the difference is above zero.
Difference in correct runs: +29.2 percentage points, 95% interval from +8.3 to +50.0.
Tasks: 8 improved, 1 worse, 15 unchanged.
...
  worse (1): hurt "The lamp was broken and I cut my hand on it."
Critical rules broken (1): rule refund without an order number: 1 of 24 runs, before 1 of 24
...
BETTER is not permission to release. A check only says whether the edit helped on these tasks.
```

The edit helped, and the output shows what to look at next. A customer who cut a hand now gets a new
lamp and no longer a person. And both versions pay money back without an order number, which this
shop never allows.

## How do I connect my own agent?

Put a file `hel.yaml` next to your agent:

```yaml
agent: python3 agent.py
tasks: tasks.jsonl
```

For each run HEL starts the `agent` command and writes one task to its standard input. The agent
prints its answer on a line of its own. HEL reads the last such line and ignores all others.

```text
HEL writes:    {"input": "I forgot my password.", "metadata": {}}
Agent prints:  {"output": "reset the password"}
```

`output` can be any JSON value. A crash, a timeout, no answer or `{"error": "the reason"}` is a
failed run.

**A function call.** With `agent: wrapper.py:ask` HEL calls the Python function `ask` and takes what
it returns. Each run is a new process, so a start-up happens every time. A wrapper can be this
short:

```python
from my_agent import Agent  # your own code

MODEL = "the model that you want to test"


def ask(task):
    answer = Agent().run(task["input"])
    if answer.model != MODEL:
        raise SystemExit(75)
    return {"output": answer.text, "cost_usd": answer.cost_usd}
```

**A model that is not available.** Many agents then use another model or a fixed text and do not say
so. Such answers look normal and spoil the comparison. End with exit code 75 instead, as above. HEL
calls this a service failure. It repeats the run once, together with the same run of the other
version, and does not count it as a mistake.

**A server.** Let the command start the server from the current folder on a free port, ask one
question and print the answer. HEL stops the server when the command ends. A server that already
runs elsewhere is the same for both versions, so your edit is not measured.

**Only what you judge belongs in `output`.** With a time, a token count or a random id inside it,
two equal answers look different. HEL then cannot tell you that the edit changed nothing, and asks
for grades that you do not need.

**Your Python environment.** A virtual environment inside your project is found and used. If yours
lies elsewhere, do not activate the one of HEL, because it would hide yours. Call HEL by its full
path: `~/harness-evolution-lab/.venv/bin/hel check`.

## Which tasks do I need?

Write one task per line in `tasks.jsonl`:

```json
{"id": "hurt", "input": "The lamp was broken and I cut my hand on it.", "expected": "ask a person"}
```

You need 20 different situations, not 20 wordings. A verdict needs at least 8, and 20 to 40 is a
good number. Add situations that work today too, because an edit can break them.

These keys are optional:

- `id`: the name of the task in the output.
- `group`: the same text for several wordings of one situation. They then count once towards the 8.
- `category`: HEL warns when an edit makes one category worse.
- `metadata`: a JSON object that the agent gets next to `input`, such as a user or a date.

The agent gets only `input` and `metadata`, and it does not find the task file in its folder.

## Who decides what is correct?

Without a scorer, an answer is correct when it equals `expected`. For anything else, write a script
and add `scorer: python3 scorer.py` to `hel.yaml`. The example has one with 20 lines. For each run
the scorer gets `id`, `input`, `expected`, `metadata`, `output`, `error` and `folder` as JSON.
`folder` is the place where the run happened, so the scorer can look at files that the agent wrote.
It prints one of these:

```json
{"pass": true}
{"pass": false, "broken_rules": ["refund without an order number"]}
{"pass": null}
```

**Critical rules.** Every name in `broken_rules` is a rule that must never be broken. If the new
version breaks one in more runs than the old version, `BETTER` is not possible. If it does so in
clearly more runs, the verdict is `WORSE`, even when more answers are correct.

**Missing grades.** `null` means that nobody has decided yet, as for the gift in the example, a task
without `expected`. If your scorer has a list of graded answers, it must print `null` for an answer
that is not in the list, and not `false`. With `false`, a new and good answer counts as wrong only
because nobody has looked at it. HEL names the answers that need a grade. When both versions give
the same answer, none is needed.

**Failed runs.** The scorer also judges runs without an answer, because they can break a rule too.
`output` is then `null`.

## What does HEL compare?

The new version is always your current files, with those that git does not know yet. You choose the
old one:

| What you want to judge | Command |
|:--|:--|
| What you changed since the last commit | `hel check` |
| An edit that is already committed | `hel check --old HEAD~1` |
| A whole branch, from where it left `main` | `hel check --old main` |
| One file, also without git | `hel check --old-file old.md --new-file prompt.md` |

Both versions run in copies, and each run gets a fresh one. You can keep editing during a check.
Three things follow from this:

- Files that git ignores, such as `.env` and installed packages, are the same in both versions. A
  change in them is not measured.
- The agent does not find the git history of your project.
- Everything outside the project folder is real. See
  [below](#my-agent-changes-things-outside-its-folder).

## What does the verdict mean?

The interval is the range in which the true difference probably lies, because other tasks of the
same kind would have given a somewhat different number.

- `BETTER`: the whole interval is above zero, and no critical rule was broken in more runs.
- `WORSE`: the whole interval is below zero, or a critical rule was broken in clearly more runs.
- `NOT ENOUGH EVIDENCE`: these tasks cannot tell the edit from luck. It does not mean that the edit
  does nothing. The output says what is missing.

**A small gain does not always show.** Your agent answers a little differently each time, so the
same edit can get `BETTER` in one check and `NOT ENOUGH EVIDENCE` in the next. Both are correct. In
our [simulation](adr/0021-check-verdict-separate-from-release-gate.md#where-the-numbers-come-from)
with 20 tasks, a true gain of 20 percentage points got `BETTER` in 76% of checks, and one of 10
points in 29%.

**Do not repeat a check until it says `BETTER`.** In the same simulation, ten checks of edits that
change nothing gave at least one `BETTER` in 27% of cases. Add different tasks instead. A higher
`runs` helps only if your agent often gives different answers to the same task.

**Look at the tasks listed as improved and worse after each check.** They say more about the edit
than the average does.

**`BETTER` is not permission to release.** It says nothing about situations that you did not write
down.

## What do the warnings mean?

A warning never changes the verdict.

- **The new version costs more, or is slower.** By at least 10% on average, and luck does not
  explain it. Decide whether the gain is worth it.
- **Fewer correct answers in one category.** The average can hide this. Look at the tasks of that
  category before you keep the edit.
- **Both versions gave the same answer.** Often the edit never reached the agent: it loads another
  file, uses a cache or asks a server elsewhere. To find out, make an edit that must show in every
  answer, such as "write in capital letters". If the warning stays, the agent does not use that
  file.
- **Every repeat gave the same answer.** More runs then show nothing new. Set `runs: 1`, as the
  example does, and add tasks.

## What does a check cost?

20 tasks with the default of 3 runs are 120 runs of your agent, 60 for each version. The plan shows
the number and, if it can, the cost before you say yes.

HEL cannot see prices. Let the agent print `{"output": "...", "cost_usd": 0.004}`, and HEL estimates
the next check from the newest one with costs. If the agent does not know its cost, set
`cost_per_run_usd` to the highest cost that you expect.

With `cost_limit_usd: 5` HEL starts no run that could bring the total above 5 USD. A check that
reaches its limit ends without a verdict, and you cannot continue it. If your limit is too low, HEL
names one that is enough. That one can be above the estimate, because it has room for several
expensive runs at the same time.

The limit does not cover everything. HEL learns what a run costs only at its end, so runs that cost
more than any run before them can pass the limit. The cost of `scorer` and `reset` is not included.

## My agent changes things outside its folder

The copies protect your project folder and nothing else. Your agent really sends messages and really
changes a database. Use test accounts.

If runs leave something behind, add a command that restores it, such as `reset: sh reset.sh`. HEL
calls it before every run of both versions, and then does only one task at a time. What `reset`
starts in the background ends together with it. Start a service that must stay, such as a database,
before the check.

## Where can HEL mislead me?

HEL says in each check that some protections are still missing. These cases can give you a wrong
verdict today:

- **The edit also changed the tasks or the scorer.** HEL judges both versions with the current ones.
  If the expected answers now fit the new version, it only looks better. The line `Changed files`
  names these files. If one is there, save the old one next to it, name it in `hel.yaml` and check a
  second time. Trust a verdict only if both checks give it.

  ```bash
  git show HEAD:tasks.jsonl > old-tasks.jsonl  # then set  tasks: old-tasks.jsonl
  git show HEAD:scorer.py > old-scorer.py      # then set  scorer: python3 old-scorer.py
  ```

- **The edit changed installed packages.** Both versions use the packages that are installed now.
  The old code can fail with them, and the edit looks better. Check your edit without the upgrade.
  To measure the upgrade, keep the old environment, make a second one in the project folder and name
  it in the edit: `agent: .venv-new/bin/python agent.py`. Each version starts with the command from
  its own `hel.yaml`.
- **Answers were copied from the tasks into the prompt.** The agent then only repeats them. Read the
  diff. Keep some tasks in a file outside the project that the author of the edit never sees, and
  check with them at the end.
- **You made many checks on the same tasks.** Some `BETTER` will be luck, as the numbers above show.
  HEL does not count your checks, but each one leaves a file in `.hel/`. Add new tasks from time to
  time, and check a `BETTER` that matters on tasks that you have not used yet.
- **HEL could not verify that each version runs its own files.** The output then says so, for
  example when the command does not start Python directly. Make sure that your command uses relative
  paths.

## How do I use it in a script or in CI?

`hel check --yes --json` asks nothing and prints one JSON object. Start with the keys `verdict`,
`reason`, `warnings` and `tasks`. A coding agent can keep or undo its edit by the exit code. Tell it
not to touch the tasks and the scorer.

| Exit code | Meaning |
|:--|:--|
| 0 | `BETTER` |
| 1 | `WORSE` |
| 3 | `NOT ENOUGH EVIDENCE`. With `--fail-on worse` it is 0 |
| 2 | No verdict: a wrong setting, no consent, nothing to compare, or a check that did not finish |

In CI, small task sets often give `NOT ENOUGH EVIDENCE`. With `--fail-on worse` that does not fail.
This is a step for GitHub Actions, after those that install HEL and your agent:

```yaml
- run: hel check --old origin/main --yes --fail-on worse
```

`actions/checkout` needs `fetch-depth: 0`, because HEL needs the commit where the branch left
`main`. `--yes` spends money on every push, also when only the docs changed, so set
`cost_limit_usd`. We have tried this command in a fresh clone without a terminal, but not in a CI
service yet.

## Where are the results, and how much disk does HEL need?

Each check writes one file in `.hel/`, with one line per run: the answer, the grade, the error, the
cost and the time. Git ignores the folder, and only you can read it. HEL replaces known secrets
in error texts, but it saves the answers as they are. You can delete the folder.

The copies lie in `~/.cache/hel/check`, or in the folder that `XDG_CACHE_HOME` names, and HEL
deletes them at the end. A check starts only if 5 GB stay free next to its copies. It ends without a
verdict when less than 2 GB is free.

## All settings

| Setting | Meaning | Default |
|:--|:--|:--|
| `agent` | A command, or a Python function such as `wrapper.py:ask` | required |
| `tasks` | The file with the tasks | required |
| `scorer` | A command that judges one run | compare with `expected` |
| `reset` | A command that restores the state outside the project before every run | none |
| `cost_limit_usd` | The most that all runs of a check may cost | none |
| `cost_per_run_usd` | What one run costs at most, if the agent does not report it | unknown |
| `runs` | Runs per task and version | 3 |
| `parallel` | Tasks at a time. Lower it when your provider limits requests | 4, or 1 with `reset` |
| `timeout_s` | Seconds for one run, one `reset` or one scoring | 300 |

The rules behind the verdict and their reasons are in
[ADR-0021](adr/0021-check-verdict-separate-from-release-gate.md), and those for copies and costs in
[ADR-0022](adr/0022-check-runs-an-agent-as-a-command.md). The [glossary](../GLOSSARY.md) defines the
terms.
