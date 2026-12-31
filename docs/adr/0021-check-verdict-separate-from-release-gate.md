# ADR-0021 · A check has its own verdict, separate from the release gate

Status — **accepted 2026-12-23, partly implemented**. Not implemented yet: the sections "Edits that
change the test" and "Running a check again".

`hel check` tells the author of an agent whether one edit helped. The release gate decides
whether a harness may be promoted. The two questions need different rules, so a check does not
read `control/release_gate.yaml` and does not change it.

A check returns `BETTER` only when the whole uncertainty interval of the paired difference is
above zero, `WORSE` only when it is below zero, and `NOT ENOUGH EVIDENCE` otherwise. Critical
rules can override the first of these, as described below. Cost, time, a drop in one category and
answers that never differ are shown as warnings and never decide the verdict.

## When a verdict is allowed

- `BETTER` and `WORSE` need at least 8 groups of tasks. Tasks without a group that have the same
  input form one group, and any other task without a group is its own group. The default is 3 runs
  per task and version, and the advice is 20 to 40 different situations.
- If the old or the new version gives no valid answer on all of the first 4 tasks, the check
  stops, shows the error and gives no verdict. A valid answer has the right format and does not
  have to be correct. An old version that fails to start for reasons unrelated to the edit would
  otherwise make a harmless edit look `BETTER`.
- After that start, a crash or a timeout is a failed run, counted the same way for both versions.
- Only a service failure repeats the pair, once and for both versions. If more than 10% of pairs
  are still missing, the verdict is `NOT ENOUGH EVIDENCE`. Up to that limit, `BETTER` and `WORSE`
  must hold both without the missing pairs and with each remaining service failure counted
  against the version that reported it.
- A missing grade follows the rules in the next section.
- A check that reaches its cost limit or the disk limit ends without a verdict.

## Missing grades

A scorer script can say that it has no grade for an answer, for example because nobody has judged it
yet. Such an answer is neither correct nor wrong. Counted as wrong, it would make an edit look worse
or better only because nobody has looked at the answers. Only a run that gave an answer can lack a
grade. A crash or a timeout stays a failed run.

- If both versions gave the same answer and neither has a grade, the difference of this pair is
  zero, whatever the grade would be. The pair counts. The author can therefore grade only a part of
  the answers and still get a verdict. This is right only when the scorer judges nothing but
  `output`, because HEL does not see what else it looks at. The guide says so. Two answers are the
  same when they are equal as JSON values, without the outer spaces of text. HEL compares an answer
  with `expected` in the same way.
- Any other pair with a missing grade is a missing pair, like one with a service failure. It is not
  repeated, because the scorer would have no grade again. The limit of 10% holds for both causes
  together.
- Up to that limit, `BETTER` and `WORSE` must hold without the missing pairs, and also with every
  missing grade in favour of the new version and with every one against it. In the last two a
  service failure is a failed run.
- At least 8 groups must still have a pair with a result, whatever the cause of the missing pairs.
  Only a `WORSE` that comes from a critical rule does not need this, because every run counts for a
  rule.
- If the scorer graded no answer at all, the verdict is `NOT ENOUGH EVIDENCE`, also when a critical
  rule was broken more often. If the rule alone would give `WORSE`, the reason says that one graded
  answer is enough for it.
- HEL names the tasks to grade only if their grades can change the verdict. If a critical rule rules
  out `BETTER` whatever the grades are, the reason says so.

A critical rule that a run without a grade broke counts like any other.

## Critical rules

HEL compares the number of runs that broke each critical rule. If the new version broke a rule in
more runs than the old one, `BETTER` is not possible. If the whole interval of that increase is
above zero, the verdict is `WORSE`, even when the success rate went up.

## Warnings

A warning says what HEL saw, with numbers, and what the user can do. The verdict is final before HEL
looks for warnings, so none of them can change it.

- **Higher cost or slower responses.** The new version is at least 10% higher on average, and the
  whole interval of the paired increase is above zero. Only pairs count in which both runs gave an
  answer and have the number. Response time is the time from the start of the agent command to its
  end, without copies, `reset` and scoring. HEL sees the end of a run up to 0.05 s late, so a
  smaller increase gives no warning.
- **A drop in one category.** The whole interval of the difference inside this category is below
  zero. The category needs at least 3 groups of tasks with a result. With one group a single lost
  run would give the warning. Tasks without a category form none.
- **The same answers in both versions**, in at least 90% of all pairs. The edit perhaps never took
  effect.
- **Repeats that never differ.** With two or more runs per task, each version gave one answer to
  each task every time. More runs would then cost money and show nothing new.
- **Runs that the time limit ended**, from the first one. They stay failed runs, because an edit can
  also make the agent hang. But a low `timeout_s` or too many tasks at a time can cause them too, and
  HEL cannot tell the difference. Pairs with a service failure are left out, as for the verdict.

For the two about equal answers, an answer is the same only if its grade and the broken rules are
the same too, because a scorer can also judge what a run left behind.

The `--json` output holds the numbers behind these warnings also when there is no warning.

## Edits that change the test

An edit to the agent often arrives together with an edit to its tasks or scorer. If an expected
answer changed, or if the user has a scorer script, HEL scores the same runs with the current tests
and with the tests from the old version. When the two verdicts differ, the result is
`NOT ENOUGH EVIDENCE`. If the edit adds a task's input together with its expected answer to the
agent, HEL names that task before consent and does not run it. It finds exact copies only.

## Running a check again

If nothing has changed, a second check continues from the saved runs. It finishes an interrupted
check or adds runs to a finished one, and gives one verdict on all of them. HEL also counts checks
made on the same tasks and warns when the number grows. It never blocks.

## Where the numbers come from

`scripts/simulate_check.py` prints all of them. It simulates agents that pass or fail, with 3 runs
per task and version, and calls no model. The seeds are fixed. Each number comes from 500 trials, so
chance can move it by about 4 points. Where a point names no edit, the edit helps all tasks, the hard
ones most: each task gets the same share of what it lacks to 100%.

- A true gain of 20 percentage points returned `BETTER` in 45.4% of checks with 8 tasks, 76.0% with
  20 and 96.6% with 40. For a true gain of 10 points it was 20.2%, 29.2% and 50.8%. An edit that
  repairs some tasks and does nothing for the others got less with 20 tasks: 58.2% for 20 points and
  23.4% for 10.
- An edit that changes nothing returned `BETTER` in 3.2% to 4.0% of checks and `WORSE` in 2.4% to
  5.6%.
- With a true gain of 20 points on 20 tasks, twice the runs helped nearly as much as twice the tasks
  when the edit helps all tasks, the hard ones most: 94.6% and 96.6% instead of 76.0%. When it
  repairs some tasks, twice the tasks helped more: 88.0% against 73.8%, instead of 58.2%.
- Ten checks of edits that change nothing, on the same 20 tasks, returned at least one `BETTER`
  in 26.8% of trials. That is why repeated checks need a visible count.
- With no true gain and up to five attempts on 20 tasks, starting over returned a false `BETTER`
  in 15.2% of trials and adding runs in 9.8%. Adding runs reduces lucky results but does not remove
  them.
- With a true gain of 20 points on 20 tasks, a rule broken in 1 of 60 runs before and 5 of 60
  after still allowed `BETTER` in 38.4% of trials under a softer rule, which blocked only a
  never-seen violation or a clear increase. The accepted rule allowed it in 3.6%. The price: when
  both versions break a rule in 1 of 60 runs, chance lowers `BETTER` from 76.0% to 52.0%.

## Why not reuse the gate

The gate also limits cost to 1.15 times and p95 latency to 1.10 times the incumbent. Those are
owner policy for a promotion. In a check they would hide a real gain behind a small extra cost,
and ordinary jitter in response time would reject good edits. Loosening the gate instead would
weaken every existing release decision.

## Consequences

`BETTER` is not permission to release. The two sets of rules can disagree about the same edit,
and the output of a check must say which question it answers. An edit that repairs an agent that
always crashed gets the start error, not `BETTER`.
