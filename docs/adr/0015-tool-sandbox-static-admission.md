# ADR-0015 · Static admission for executable tool evolution

Status — **limited GO on 2026-12-16**. Following the initial NO-GO and
[reference isolation checks](../research/p9-runner.md), the owner approved
an [isolated tool change and rollback](../research/p9-trial.md).
General execution and deployment remain disabled.

## Decision

P9 accepts only typed, inert proposals for one initial edit surface:
`tools/payment_reconciliation.py`. `hel.control.tool_sandbox` validates metadata and
returns a plan, but cannot apply a patch, import candidate code, start a process,
create a workspace, access a daemon, make a network request, or mount anything.
The reference payment reconciliation helper is pure, deterministic, cents-only and
used solely for fixed conformance vectors. This static interface never executes a candidate.

Every proposal supplies a patch id, the explicit `pure` capability and no other
capability, source-content SHA-256, immutable parent SHA-256, expected parent
SHA-256 per edit, proposal provenance and a reviewed image digest. The candidate
supplies the digest, but preflight checks it against a separately supplied trusted
digest allowlist, which defaults to empty. Static validation rejects any path outside the single allowed source file,
all manifest/test/scorer/dependency/gate paths, path traversal, parent mismatch,
digest mismatch and obvious capability tokens. Static checks are defence in depth;
they do not prove a Python source blob harmless.

The preflight plan records CPU, wall time, process, memory and output limits; OS
network isolation; immutable inputs; a disposable workspace; a credential-free
mount; an image digest; the patch digest; and the immutable parent rollback target.
It refuses incomplete host-isolation evidence. The only possible otherwise-valid
result today is `NO_GO_PENDING_HUMAN_APPROVAL`. There is no `GO` result. The separate
P9 Docker plumbing may run only a trusted reference verifier after approval; it has
no candidate-code execution path.

The static plan only identifies the rollback target. A separate, opt-in trial
uses its own pinned admission for two specific patches of the trusted parent.
The host validates provenance, verifies exact source and image digests, checks
isolation and stages only those bytes. It restores the parent after each patch
and replays the original tool in a clean container.

## Threat model and boundaries

| Boundary | Risk | Required control | Current state |
|---|---|---|---|
| Candidate source text | Arbitrary code, hidden side effects | Keep inert; typed static validation; allow one source path | implemented |
| Host paths and parent | Traversal, mutation, rollback ambiguity | Relative allowlist; immutable digest match; disposable workspace | read-only mount and scratch rollback verified |
| Secrets and credentials | Exfiltration | No credentials mounted; fail closed | reference environment and mounts tested |
| Network | Exfiltration or remote control | OS-level network namespace, not application policy | tested with fixed Docker fixtures |
| Resources and child processes | DoS or escaped descendants | CPU/wall/process/memory/output limits and a reaper | tested with fixed Docker fixtures |
| Image and verifier | Unreviewed runtime or self-verification | Reviewed immutable image; trusted external verifier | separate pinned tool and verifier images tested |
| Artifacts and logs | Private data or executable payload | Record digests, limits and exit reason; redact inputs | trusted reference receipt implemented |

The candidate does not receive secrets, parent write access, the verifier identity,
or any authority to promote. The control plane does not trust candidate-provided
claims about sandboxing. The host adapter must independently attest every required
isolation primitive. Missing, unsupported or ambiguous evidence is a refusal.

## Owner decision

The initial NO-GO applied until the Docker reference tests and follow-up
approval. The owner then gave GO for an isolated change and rollback. This
covers the two reviewed sources in `scripts/run_tool_trial.py`. No interactive
source, uploaded code or arbitrary proposal can be supplied to that command.
Changing a pin requires re-review. The default allowlists remain empty.

## Consequences and limitations

Both the accepted-for-review and deliberately faulty variants were restored
in the scratch workspace. The real source in the checkout stayed unchanged.
The scope excludes arbitrary-code hosting, external services and deployment.
See the [trial evidence](../research/p9-trial-v1.json).
