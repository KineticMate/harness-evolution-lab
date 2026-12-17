# P12 review and freeze controls

`hel.studies.challenge_review` validates DEV-derived paired families before any
paraphrase is reviewed. It rejects duplicate IDs, mixed seed families, controls
that change facts, contrasts that change more than their declared causal field,
and conservative overlap with reserved independent prompts.

The synthetic agent contract is side-effect-free: every challenge outcome must
declare `action="none"` and the independently declared reply label. Broken
agents that attempt a refund or claim the wrong label fail. Labels are not read
from the scorer under test.

A freeze requires one explicit named human `accept` decision per case plus at
least one independently authored fresh-family reservation. Its manifest records
case/review checksums, causal coverage and difficulty. It remains
`reviewed_dev_candidate_not_promoted`; no function creates SELECTION, SEALED,
release or deployment input. The destination must be new.

```bash
.venv/bin/python scripts/challenge_review_freeze.py \
  --review-input artifacts/studies/p12-review-input.json \
  --version p12-dev-v1 --output artifacts/studies/p12-reviewed-dev-v1
```

The generic command requires explicit decisions with the SHA-256 of every
reviewed case. The [owner approval](p12-dev-approval.json) on 2026-12-16
covered all six rules for all 288 cases, exclusively on DEV. It was a review
of template rules across the entire specified bundle. Each case inherits its
corresponding decision. Reproduce this specific [manifest](p12-dev-manifest.json)
from a fresh [DEV replay](p12-replay.md) with the following command.

```bash
.venv/bin/python scripts/reproduce_p12_review.py \
  artifacts/studies/p12-candidates/challenge-candidates.json \
  "$(mktemp -d)/freeze"
```

The original split is fixed at DEV before generation. All paraphrases inherit
that split. Three independently authored public family concepts are reserved
in `tests/fixtures/p12-reservations.json`. These were authored by a separate
subagent without the existing examples. They have no gold labels or sealed
status. Overlap checks compare normalized wording and structured causal facts.
The independent balance oracle checks labels and pair consistency. The checks
cannot exclude all semantic paraphrases across languages. Use independent
review before any new evaluation. Difficulty buckets show v1 observed errors,
abstentions and matches per category, with one bucket per case.

`hel.control.challenge_vault` now provides that separate local-only protocol for
synthetic tests: it accepts exactly one checksummed, independently authored fresh
family with distinct author/reviewer roles, rejects DEV lineage, and exposes only
integer aggregates. A SQLite `BEGIN IMMEDIATE` ledger reserves each query before
execution, so concurrent and failed queries both consume the fixed limit. It does
not read or modify any existing HEL sealed task or dataset.

The vault assumes a trusted runner and an access-controlled filesystem. It is not a process sandbox. No private benchmark was populated.

The public review record uses a role in place of the reviewer name. The review checksum reflects that redaction. The approved bundle and task checksums are unchanged.
