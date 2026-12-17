# P9 runner and local Docker evidence

The P9.2 runner is fail-closed local Docker plumbing. It checks the candidate and
verifier immutable image digests against separate trusted allowlists, both deny-all
by default, then uses local-only image inspection. It has no pull, login, build,
daemon-start or remote API path. Candidate source is never mounted, applied,
imported or executed.

Only a reviewed external verifier can run over inert JSON payment-reference fixtures.
The Docker command uses `--pull never`, `--network none`, a read-only root,
unprivileged uid, dropped capabilities, `no-new-privileges`, Linux/seccomp daemon
admission, PID/memory/CPU/wall/output limits, read-only inputs, noexec tmpfs, a
minimal explicit environment and no credential mounts. Streaming output is bounded;
timeout or overflow cancels then force-removes the named container.

The verifier must return an exact JSON attestation for the reference-case hash. The
receipt records patch hash, image/command, limits, output hashes/bytes, exit reason
and immutable-parent rollback target. Candidate application is always false.

Fake-runtime tests cover approval denial, disabled candidate execution, unsupported
host, missing image, deterministic verifier receipts, immutable rollback, bad
attestation, output overflow, and split/duplicate/missing-data fixtures. They are
not Docker-containment evidence. The later [P9.3 experiment](p9-trial.md) has separate
approval limited to the two controlled changes.

Run the offline contract check with the following command.

```bash
.venv/bin/python scripts/verify_tool_runner.py
```

## Local Docker retry · 2026-12-16

After the owner started Docker Desktop, five opt-in tests passed on Docker Engine
29.1.3, Linux arm64, builtin seccomp and cgroup v2. The test image contains an
independent known-answer checker over three synthetic JSON cases. It adds one
file to a pinned official Python Alpine base. Only its fixture directory is
used for the build. The [receipt](p9-docker-receipt.json) uses the **synthetic**
patch and placeholder parent from the unit tests. The approval flag and both
image lists are fixture inputs scoped to this test. They confer no authorization
on any patch, runtime image or production run.

| Check | Observation |
|---|---|
| Reference replay | Two identical receipts for split payment, full duplicate and missing captures |
| Corrupt answer | Changing the expected duplicate excess to zero returned exit 2 with no attestation |
| Isolation, twice | UID/GID 65534, no effective capabilities, no new privileges, seccomp filtering, read-only root and inputs, failed writes, fresh noexec scratch, allowlisted environment and no Docker socket |
| Network | Only loopback was up. Inactive tunnel devices were present. No IPv4 routes. Both IPv4 and IPv6 UDP route checks returned ENETUNREACH without sending packets. |
| Resource controls | Container reported one CPU quota, two seconds per process, two PIDs, 128 MiB memory and zero swap. These limits were read back without stressing the host. |
| Output | 8193 bytes produced, 4096 retained, output_limit recorded. Docker log storage disabled. |
| Timeout | A child confirmed startup and slept for 20 seconds while its parent waited. The supervisor stopped the container at the four-second deadline. Docker listed no surviving test containers after each test. |

The runner targets the local Unix socket at `/var/run/docker.sock`. A missing
socket, unavailable control, non-builtin seccomp or unsupported daemon fails
preflight. The run command uses an empty Docker client configuration to prevent
implicit proxy credentials. Neither the workspace nor the project environment
file is mounted.

## Reproduction on the tested host

Inspect the Dockerfile and checker first. The opt-in suite requires the exact
local test image ID. Building separately may require downloading the pinned
Linux arm64 base. A rebuild can change the local image ID. Inspect the new
image before using its ID in the test. The regular pytest suite stays offline.

```bash
docker build --network=none --pull=false --provenance=false \
  -t hel-p9-local:smoke-20261216 tests/fixtures/p9-docker
docker image inspect hel-p9-local:smoke-20261216 --format '{{.Id}} {{json .Config}}'
HEL_P9_TEST_IMAGE=sha256:a164a15257d81fda2fab03f8d17b75f0a9c8b772797eaff1f9374bb2058d816e \
  .venv/bin/pytest -qs tests/docker_p9.py --durations=10
.venv/bin/pytest -q tests/test_tool_runner.py tests/test_tool_sandbox.py
```

This reference check alone covers a trusted fixture on one host. The owner
subsequently authorized the [P9.3 isolated trial](p9-trial.md) after these
checks. General candidate execution remains disabled.
