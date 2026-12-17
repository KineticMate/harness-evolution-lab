# HEL domain documentation

Read [GLOSSARY.md](../../GLOSSARY.md) before naming concepts in code, test cases,
reports or issue titles. The repository has one shared vocabulary.

The [decision records](../adr/) explain the evaluation design and its limits.

- [0005-sealed-holdout.md](../adr/0005-sealed-holdout.md) defines split isolation and release evidence.
- [0007-stateful-digital-twin.md](../adr/0007-stateful-digital-twin.md) defines the simulated service and state checks.
- [0014-held-out-situations.md](../adr/0014-held-out-situations.md) records the limits of `orders-v2`.
- [0015-model-tier-study.md](../adr/0015-model-tier-study.md) records what the policy-only comparison does and does not establish.

If a proposed change contradicts a decision, state the conflict in the change or issue
and explain why the decision should be reconsidered. Do not silently weaken split
isolation, scoring or release gates.
