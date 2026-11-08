#!/usr/bin/env bash
# Run this the moment you know what is wrong, BEFORE you fix it.
# The first diagnosis time is kept. Running it again never changes it.
set -euo pipefail
cd "$(dirname "$0")"
[ -f .state/active ] || { echo "No active fault."; exit 1; }
if [ -f .state/t_diag ]; then
  echo "Diagnosis time was already recorded: $(cat .state/t_diag) seconds. That time is kept."
  if [ -n "$(cat .state/diagnosis.txt 2>/dev/null)" ]; then
    echo "Your diagnosis text is already saved."
    exit 1
  fi
else
  t=$(( $(date +%s) - $(cat .state/t0) ))
  echo "$t" > .state/t_diag
  echo "Diagnosis time recorded: ${t} seconds."
fi
read -r -p "Your diagnosis, in one sentence: " text
printf '%s\n' "$text" > .state/diagnosis.txt
echo "Diagnosis saved."
