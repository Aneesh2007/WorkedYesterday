#!/bin/bash
# Run the independent test files side by side. Fails if any of them fails.
cd "$(dirname "$0")/.." || exit 1
export PYTHONPATH="$PWD:$PWD/tests" PYTHONDONTWRITEBYTECODE=1
logs=$(mktemp -d); pids=()
for file in tests/test_*.py; do
    python3 "$file" >"$logs/$(basename "$file")" 2>&1 & pids+=($!)
done
status=0
for pid in "${pids[@]}"; do wait "$pid" || status=1; done
for log in "$logs"/*; do echo "== $(basename "$log")"; cat "$log"; done
rm -r "$logs"; exit $status
