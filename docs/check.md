# Did your edit make the agent better?

You changed a prompt, a tool or some code of your agent. `hel check` runs the old and the new
version on the same tasks and gives one verdict: `BETTER`, `WORSE` or `NOT ENOUGH EVIDENCE`. HEL
starts your agent as a command, so its language and framework do not matter. HEL itself sends
nothing anywhere.

`hel check` is a preview. You need git, Python 3.11 or newer, and macOS or Linux. So far it has been
tried on macOS and on Ubuntu. If you get stuck or do not believe a verdict, please
[tell us](https://github.com/KineticMate/harness-evolution-lab/issues/new?template=hel-check.yml).

## A first check

The example is in the repository, so install HEL from there:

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
shop never allows. All the new words [come from these tasks](#where-can-hel-mislead-me), so other
messages will gain less.

## How do I connect my own agent?

For your own agent you do not need the repository: `python -m pip install harness-evolution-lab` is
enough, from version 0.2.0 on.

Put a file `hel.yaml` next to your agent:

```yaml
agent: python3 agent.py
tasks: tasks.jsonl
```

Commit it with the tasks and any wrapper, but not yet your edit of the agent. If the old version
lacks a file that `agent` names, HEL copies that file into it, but not what it imports.

For each run HEL starts the `agent` command and writes one task to its standard input. The agent
prints its answer on a line of its own. HEL reads the last such line and ignores all others.

```text
HEL writes:    {"input": "I forgot my password.", "metadata": {}}
Agent prints:  {"output": "reset the password"}
```

`output` can be any JSON value. A crash, a timeout, no answer or `{"error": "the reason"}` is a
failed run.

**A function call.** With `agent: wrapper.py:ask` HEL calls the Python function `ask`. It returns
either the same object that a command prints, or the answer alone. An object without `output` or
`error` counts as the answer. Each run is a new process, so a start-up happens every time. A wrapper
can be this short:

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
calls this a service failure, repeats this run of both versions once and does not count a mistake.

**A server.** Let the command start the server from the current folder on a free port, ask one
question and print the answer. HEL stops the server when the command ends. Start it as a normal
child process and not detached (`setsid`, `--daemon`, `start_new_session`): HEL cannot stop a
detached one, and it could answer for the other version. A server that already runs elsewhere is the
same for both versions, so your edit is not measured.

**Only what you judge belongs in `output`.** With a time, a token count or a random id inside it,
two equal answers look different, and HEL cannot tell you that the edit changed nothing. And
everything that you judge belongs there, because HEL compares only `output`. If your scorer looks at
a file or a database, let the agent or its wrapper put what it wrote there into `output` too.

**Your Python environment.** A virtual environment inside your project is found and used. If yours
lies elsewhere, leave the one of HEL with `deactivate`, activate your own and call HEL by its full
path, such as `~/harness-evolution-lab/.venv/bin/hel check`.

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
- `category`: HEL warns when an edit makes one category clearly worse.
- `metadata`: a JSON object that the agent gets next to `input`, such as a user or a date.

The agent gets only `input` and `metadata`. The task file is not in its folder, but the scorer is.
If your agent reads files by itself, keep a list of graded answers outside the project and open it
by its full path.

## Who decides what is correct?

Without a scorer, an answer is correct when it equals `expected`. For anything else, write a script
and add `scorer: python3 scorer.py` to `hel.yaml`. The example has a short one. For each run the
scorer gets `id`, `input`, `expected`, `metadata`, `output`, `error` and `folder` as one JSON object
on its standard input. `folder`
is the place where the run happened, so the scorer can look at files that the agent wrote. The
scorer itself runs in a copy of your current files, and what it writes there is lost. It prints one
of these:

```json
{"pass": true}
{"pass": false, "broken_rules": ["refund without an order number"]}
{"pass": null}
```

**Critical rules.** Every name in `broken_rules` is a rule that must never be broken. If the new
version breaks one in more runs than the old version, `BETTER` is not possible. If it does so in
clearly more runs, the verdict is `WORSE`, even when more answers are correct.

**Missing grades.** `null` means that nobody has decided yet, as for the task `gift` in the example.
If your scorer has a list of graded answers, it must print `null` for an answer that is not in the
list, and not `false`. With `false`, a new and good answer counts as wrong only because nobody has
looked at it. When both versions give the same answer, no grade is needed. That is right only if
`output` holds everything that you judge.

HEL names the tasks that need a grade. Their answers are in the file of the check in `.hel/`, in the
lines with `"passed": null`. Grade them and check again. That makes and pays for all runs again, and
new answers can need a grade too. If more than 10% of the pairs of runs have no result, the verdict
is always `NOT ENOUGH EVIDENCE`.

**Failed runs.** The scorer also judges runs without an answer, because they can break a rule too.
`output` is then `null`.

## What does HEL compare?

The new version is always your current files, with those that git does not know yet. The old version
has neither those files nor a folder that holds nothing else. So let git ignore what your agent
writes, and commit data that both versions need. You choose the old version:

| What you want to judge | Command |
|:--|:--|
| What you changed since the last commit | `hel check` |
| An edit that is already committed | `hel check --old HEAD~1` |
| A whole branch, from where it left `main` | `hel check --old main` |
| One file, also without git | `hel check --old-file old.md --new-file prompt.md` |

Both versions run in copies, and each run gets a fresh one. This has four effects:

- You can keep editing during a check, unless the output tells you not to.
- Files that git ignores, such as `.env`, installed packages and build output, are the same in both
  versions. A change in them is not measured.
- The agent finds neither the git history of your project nor its cache folders, such as `.cache`.
  The line `Left out of both copies` names them. Keep data for the agent in another folder.
- [Everything outside the project folder is real](#my-agent-changes-things-outside-its-folder). But
  a relative path that leaves the project, such as `../shared`, finds nothing in a copy. Write a
  full path, or put a link into the project. HEL repairs links.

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
with 20 tasks, a true gain of 20 percentage points got `BETTER` in 58% to 76% of checks, and one of
10 points in 23% to 29%. It depends on the kind of edit.

**Do not repeat a check until it says `BETTER`.** In the same simulation, ten checks of edits that
change nothing gave at least one `BETTER` in 27% of cases. Add different tasks instead. A higher
`runs` helps only if your agent often gives different answers to the same task.

**Look at the tasks listed as improved and worse after each check.** They say more about the edit
than the average does. With several runs per task, HEL adds how many of them were correct, such as
`(3 correct, now 2)`. One run fewer is often only luck. Look first at a task that falls from 3 to 0.

**`BETTER` is not permission to release.** It says nothing about situations that you did not write
down.

## What do the warnings mean?

A warning never changes the verdict.

- **The new version costs more, or is slower.** By at least 10% on average, and luck does not
  explain it.
- **Fewer correct answers in one category.** The average can hide this. HEL warns only for a
  category with at least 3 different tasks. With a few more, even a loss of half of them gives no
  warning. The list of worse tasks shows it.
- **Both versions gave the same answer.** Often the edit never reached the agent. To find out, make
  one that must show in every answer, such as "write in capital letters". If the warning stays, the
  agent loads another file, uses a cache or asks a server elsewhere.
- **Every repeat gave the same answer.** Set `runs: 1`, as the example does, and add tasks.
- **The time limit ended some runs.** They count as failed runs, although the agent was perhaps only
  slow. Raise `timeout_s` if it needs more time. If your computer or your provider is too busy, lower
  `parallel`. HEL cannot tell these reasons apart. If only the new version has such runs, look at the
  edit first.

## What does a check cost?

20 tasks with the default of 3 runs are 120 runs of your agent. The plan shows this number and, if
known, the cost before you say yes.

HEL cannot see prices. Let the agent print `{"output": "...", "cost_usd": 0.004}`, and HEL estimates
the next check from the newest one with costs. If the agent does not know its cost, set
`cost_per_run_usd` to the highest cost that you expect.

With `cost_limit_usd: 5` HEL starts no run that could bring the total above 5 USD. As long as no
earlier check has costs, a limit also needs `cost_per_run_usd`. Remove it after the first check if
your agent prints its cost, because HEL uses it in place of measured costs. A check that reaches its
limit ends without a verdict, and you cannot continue it. If your limit is too low, HEL names one
with room for several expensive runs at the same time.

HEL learns what a run costs only at its end, so runs that cost more than any run before them can
still pass the limit. The cost of `scorer` and `reset` is not included.

## My agent changes things outside its folder

The copies protect your project folder and nothing else. Your agent really sends messages and
changes databases. Use test accounts.

If runs leave something behind, add a command that restores it, such as `reset: sh reset.sh`. HEL
calls it before every run of both versions, and then does only one task at a time. What `reset`
starts in the background ends together with it. Start a service that must stay, such as a database,
before the check.

## Where can HEL mislead me?

The preview still lacks some protections. These cases can give you a wrong verdict today:

- **The edit also changed the tasks or the scorer.** HEL judges both versions with the current ones.
  If the expected answers now fit the new version, it only looks better. The line `Changed files`
  names at most ten files. `git diff --stat COMMIT` shows all, with the commit from the line
  `Old version`. If an `expected` value, a grade or the code of the scorer changed, check a second
  time with the old files, and trust a verdict only if both checks give it. Grades for answers that
  had none are fine.

  ```bash
  git show COMMIT:./tasks.jsonl > old-tasks.jsonl
  git show COMMIT:./scorer.py > old-scorer.py
  ```

  Then set `tasks: old-tasks.jsonl` and `scorer: python3 old-scorer.py`. If the scorer reads a list
  of grades, save the old list too and let `old-scorer.py` open it.

- **The edit changed installed packages.** Both versions use the packages that are installed now.
  The old code can fail with them, and the edit looks better. Check your edit without the upgrade.
  To measure the upgrade, make a second environment in the project folder. Commit an `agent` that
  names the old one, such as `.venv/bin/python agent.py`, or its full path if it lies outside the
  project. Then edit it to `.venv-new/bin/python agent.py`. The output must name another Python for
  each version.
- **The edit changed code that you build.** Git ignores build output such as `dist/`, so the old
  version runs the new code. Put the build into the command, such as
  `agent: sh -c "npm run build >&2 && node dist/agent.js"`, and commit that before the edit. The
  build then happens before every run and counts towards `timeout_s` and the response time.
- **Answers were copied from the tasks into the prompt.** The agent then only repeats them. Read the
  diff. Keep some tasks in a file outside the project that the author of the edit never sees, and
  check with them at the end.
- **You made many checks on the same tasks.** Some `BETTER` will be luck. HEL does not count your
  checks, but each one leaves a file in `.hel/`. Add new tasks from time to time, and check a
  `BETTER` that matters on tasks that you have not used yet.
- **HEL could not verify that each version runs its own files.** The output says why, such as a
  command that does not start Python directly or a file with a full path into your project. Use
  relative paths for files inside the project.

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

In CI, small task sets often give `NOT ENOUGH EVIDENCE`, so use `--fail-on worse`. Where the agent
did not change, as on `main`, the exit code is 2. So run the check only for pull requests that
change the agent, here in GitHub Actions:

```yaml
on:
  pull_request:
    paths: ["agent.py", "prompts/**"] # the files of your agent
```

The step comes after those that install HEL and your agent:

```yaml
- run: hel check --old origin/main --yes --fail-on worse
```

`actions/checkout` needs `fetch-depth: 0`, because HEL needs the commit where the branch left
`main`. `--yes` spends money on every push to such a pull request, so set `cost_limit_usd` and
`cost_per_run_usd`. A fresh clone has no earlier check with costs. We have not tried this in a CI
service yet.

## Where are the results, and how much disk does HEL need?

Each check writes one file in `.hel/`, with one line per run: the answer, the grade, the error, the
cost and the time. Git ignores the folder, and only you can read it. HEL replaces known secrets
in error texts, but it saves the answers as they are. You can delete the folder.

The copies lie in `~/Library/Caches/hel/check` on macOS and in `~/.cache/hel/check` on Linux, or
under `XDG_CACHE_HOME`, and HEL deletes them at the end. If your agent skips hidden folders by their
full path, it finds no files under `.cache`. Then set `XDG_CACHE_HOME` to a folder without a dot in
its path. A check starts only if 5 GB stay free next to its copies. It ends without a verdict when
less than 2 GB is free.

Most Linux disks, such as ext4, cannot share data between copies. HEL then copies the whole project
for each run, and twice with `scorer` or `reset`, with the packages installed in it. The plan shows
the size of a copy. Keep a large virtual environment outside the project folder. All runs then share
it.

## All settings

| Setting | Meaning | Default |
|:--|:--|:--|
| `agent` | A command, or a Python function such as `wrapper.py:ask` | required |
| `tasks` | The file with the tasks | required |
| `scorer` | A command that judges one run | compare with `expected` |
| `reset` | A command that restores the state outside the project before every run | none |
| `cost_limit_usd` | The most that all runs of a check may cost | none |
| `cost_per_run_usd` | What one run costs at most. Replaces measured costs in the estimate | none |
| `runs` | Runs per task and version | 3 |
| `parallel` | Tasks at a time. Lower it when your provider limits requests | 4, or 1 with `reset` |
| `timeout_s` | Seconds for one run, one `reset` or one scoring | 300 |

[ADR-0021](adr/0021-check-verdict-separate-from-release-gate.md) explains the rules behind the
verdict, and [ADR-0022](adr/0022-check-runs-an-agent-as-a-command.md) those for copies and costs.
The [glossary](../GLOSSARY.md) defines the terms.
