# Provenance

This is an unmodified, single-task Harbor-format fixture copied from
`rsi-gear/agent-hitch`, commit
`4c884898e880655312858e8be1d67b091ac8a52b` (2026-11-18), path
`docs/guide/examples/hello-hitch/`.

Upstream URL: https://github.com/rsi-gear/agent-hitch/tree/4c884898e880655312858e8be1d67b091ac8a52b/docs/guide/examples/hello-hitch

The upstream repository is Apache-2.0. The full Apache-2.0 text is in this
repository's root `LICENSE`; the digest below records the upstream license file.
This fixture is intentionally benign: it asks for one exact text file. It has no
network, security, biological, weapons, or destructive-system objective.

## Pinned file digests

```
c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4  upstream LICENSE
ae9a306224daa47ee039710a0378a66d20e98e6d0a09ee094f62994f2d4f70c1  hello-hitch/task.toml
f15376323fd3b423ddbcdb92259a9dfe3de9d8bc9f5020104de63a4feaccfe71  hello-hitch/instruction.md
1379e9d13185f5baddfafa89d7458faf7c19410b1d5a0253f2602f1020bd0199  hello-hitch/environment/Dockerfile
2881f83c22affc5f1b9b3b16090912db8d66d0e34aeebebde91209f9133665aa  hello-hitch/tests/test.sh
```

The original Dockerfile and verifier are retained as source evidence. HEL's
offline runner does not build the image and does not execute this verifier.
It uses a separately pinned host verifier whose exact rule is equivalent for
this task and whose digest is recorded with each result.
