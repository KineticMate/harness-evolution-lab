#!/bin/sh
# Exercise the packaged CLI with core dependencies only. No project environment is loaded.
set -eu
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
uv build --offline --wheel --out-dir "$tmp"
uv venv --offline --python "${PYTHON:-python3}" "$tmp/venv"
uv pip install --offline --python "$tmp/venv/bin/python" "$tmp"/*.whl
cd "$tmp"
mkdir home
run_demo() {
    env -i HOME="$tmp/home" PATH=/usr/bin:/bin "$tmp/venv/bin/hel" runtime "$@"
}
run_demo demo evidence > observed.json
run_demo audit-demo evidence > replay.json
cmp observed.json replay.json
if run_demo demo evidence 2>/dev/null; then
    echo "Demo unexpectedly replaced its evidence" >&2
    exit 1
fi
printf '{}\n' > evidence/health.json
if run_demo audit-demo evidence 2>/dev/null; then
    echo "Audit unexpectedly accepted modified evidence" >&2
    exit 1
fi
cat observed.json
