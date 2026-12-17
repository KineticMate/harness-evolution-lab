# Harbor hello-hitch import

The first Harbor bridge imports exactly one upstream task: the `hello-hitch`
example from `rsi-gear/agent-hitch` commit `4c884898e880655312858e8be1d67b091ac8a52b`.
It is a benign file-output task. Provenance, upstream paths and SHA-256 digests
are in `tests/fixtures/harbor-hello-hitch-v0.2.19/SOURCE.md`.

The upstream task declares a public Docker network. HEL does not build that image,
does not run Harbor, and does not execute its Docker verifier. Instead, it validates
the pinned source files, runs two reviewed local solutions in fresh temporary
workspaces, and scores the resulting artifact through one local Python verifier.
That verifier has a clean environment and CPU, address-space, file-size, file-count
and wall-time limits where the host permits them. Its digest is included in every
result. Every result also lists which limits were enforced and which the host
reported as unsupported. The runner itself has no network operation and passes no
credentials.

This is not a general sandbox for arbitrary agent commands. There is deliberately no
generic command API. A future adapter must supply OS-level network isolation before
it can execute untrusted model-generated shell commands.

The two runtimes are `python` and `shell`. They write the same requested artifact
and are scored by the identical host verifier.

Run `python scripts/verify_harbor_hello_hitch.py` to validate the source digests and
both implementations. It requires no Docker, Harbor installation, credentials or
network access.
