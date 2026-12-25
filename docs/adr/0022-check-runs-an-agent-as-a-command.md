# ADR-0022 · A check runs the agent as a command, not through an adapter

Status — **accepted 2026-12-23, partly implemented**. Not implemented yet: the `prepare` command, and
the stop when an edit changes the project's dependencies. Tried so far on macOS
and on Ubuntu 24.04 under WSL 2.

`hel check` starts the user's agent as an ordinary command: one task as JSON on standard input,
one answer as JSON on standard output. A shortcut for a Python function wraps the same contract.
The old version is the last commit and the new version is the current files, so one check covers
prompts, tools and code together.

## Why not an adapter

An adapter gives HEL recorded tool calls, replay and a simulated service. It also requires Python
and HEL's own interfaces, and the public SDK accepts deterministic adapters only. People with a
working agent, often not written in Python, would have to rewrite it before the first result.

## Both versions run from copies

At the start HEL copies the project twice, in the same way, to a private folder outside the
repository, and restores one copy to the old version. The user can keep editing during a check.
Running the new version in place would mix a later edit into the result, and in a prototype that
turned an edit without effect into `BETTER`. Ignored files such as installed packages and local
settings are part of both copies.

Each run starts in its own folder with the same files as the copy of its version. Files left by one
run would otherwise decide the next one, and tasks that run at the same time would overwrite each
other's files.

Copies share their data where the disk supports copy-on-write. HEL tries this in its own folder,
because the name of a system does not tell. Elsewhere it makes ordinary copies and lowers the
number of tasks at a time until they fit. A check starts only if 5 GB stay free next to all of its
copies, and it ends without a verdict when less than 2 GB is free, because agents and other
programs write too.

Each check holds a lock on a file next to its folder. The system gives the lock back when the
process ends, also when it was killed, so the next check removes the folders whose lock nobody
holds. A process number would not prove that, because another program can get the same number. HEL
leaves alone everything in its cache without such a file, because a name does not prove that HEL
made a folder. On a disk without locks it removes nothing.

HEL never copies `.git`. Each copy gets a new repository with one commit and no history. A check
therefore never writes to the user's index, branch or working files, and the agent cannot read
expected answers from old commits. An agent that needs the project's history does not find it.

A copy can silently load the original code. An editable Python install, for example, points back to
the original folder, and in a local test the old version ran the new code. HEL may repair such
paths, but only inside its own copies. It then checks where the project's code loads from and
stops before the first paid run unless each version loads its own files. For a language where HEL
cannot check this, the output says so next to the verdict.

Installed packages and build output are not in git. An optional `prepare` command installs or
builds the project inside both copies. If the edit changes the project's dependencies and there is
no such command, HEL stops and names the file.

## What a check costs

HEL cannot see what a run costs. The agent can report it as `cost_usd` next to its answer, or the
user declares a cost per run. A reported value that is no price, such as NaN, is no report, and the
answer next to it still counts. Before consent HEL estimates the cost of the check from the declared
cost or, without one, from the newest saved check. If neither exists, it says that the cost is
unknown.

A limit needs one of them. It must hold the estimate and also the difference between the most
expensive and the cheapest known run. HEL counts every run in progress as the most expensive one, so
with less the same costs could end the check just before its last run. HEL does not start a check
with a lower limit. It then names one with room for several expensive runs at the same time.

During the check the limit covers all runs, also those that crashed, that a service failure
repeated, or that HEL ended itself. A run without a report, such as one in progress, counts as the
most expensive run so far, or as the declared or saved cost while no run has reported one. HEL
starts a run only if it fits the limit together with all others. If it does not fit, it waits for
the runs in progress, because they can turn out cheaper. When none is left, the check ends without a
verdict. Runs that cost more than HEL expects can still pass the limit, and up to `parallel` of them
can do so at the same time, because HEL learns a cost only at the end of a run. The output then says
that the limit was passed.

The output says which part of the cost is an estimate. What the scorer and `reset` cost is not
included.

## Consequences

HEL sees the task, the answer and what the agent reports about itself. It cannot replay a run,
attribute a failure to one tool call or count model calls by itself.

The copies protect the project folder and nothing else. The agent uses its real tools, and remote
services and databases outside the project are real. HEL therefore shows the number of runs and the
estimated cost, warns about side effects and waits for consent before it starts.

When HEL ends a run early, at Ctrl-C or at the time limit, it sends SIGTERM first and waits up to
3 s, because only the agent itself can stop what it started elsewhere, such as a container. At the
end of every run HEL kills what is left in its session.

Copying, path repair and stopping whole sessions depend on the operating system. The first
version supports macOS and Linux only.
