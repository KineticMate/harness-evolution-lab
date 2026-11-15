#!/usr/bin/env bash
# End-to-end demo: observe -> replay -> evaluate -> diagnose -> propose -> compare
# -> select -> sealed holdout -> reviewable PR body. No network, no API key.
set -euo pipefail
cd "$(dirname "$0")/.."

OUT=$(mktemp)
trap 'rm -f "$OUT"' EXIT
HEL="${HEL:-hel}"
# The demo always starts from the pinned v0.1.0 baseline so its numbers are stable,
# whatever has been promoted into harnesses/search-agent since.
BASE="${BASE:-tests/fixtures/search-agent-v0.1.0}"
step() { printf '\n\033[1m== %s ==\033[0m\n' "$1"; }

step "1. Build the synthetic benchmark (the sealed split is written outside the checkout)"
$HEL dataset build

step "2. Validate the baseline harness"
$HEL harness validate "$BASE"

step "3. Run one task: trace, capsule, score"
TASK=$(grep -o '"id":"negative_constraint[^"]*"' datasets/search-v1/dev.jsonl | head -1 | cut -d'"' -f4)
RUN=$($HEL run --task "$TASK" --harness "$BASE" | tee /dev/stderr | awk '/^Run:/ {print $2}')
$HEL runs inspect "$RUN"

step "4. Replay it from the tool cassette (no live tool calls)"
$HEL replay event "$RUN"

step "5. Evolve: diagnose DEV failures, propose, gate, paired SELECTION, select"
$HEL evolve --rounds 4 --harness "$BASE" | tee "$OUT"
WINNER=$(awk '/^Final harness:/ {sub("sha256:", "", $3); print $3}' "$OUT")

if grep -q '^Decision: NO_CHANGE' "$OUT"; then
  echo "No candidate was selected; nothing to release."
  exit 0
fi

step "6. Same failing task under the selected harness (same fixture snapshot)"
$HEL replay rerun "$RUN" --harness "$WINNER"

step "7. Independent sealed holdout in a separate trusted process"
$HEL release check --baseline "$BASE" --candidate "$WINNER"

step "8. Audit log"
$HEL registry | tail -n 8
echo
echo "Reviewable PR body: artifacts/releases/*/PR_BODY.md"
echo "Nothing was promoted. A human runs: hel release approve <release_id> --reviewer <name>"
