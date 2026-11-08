#!/usr/bin/env bash
# Shows the answer key and saves the result to results.csv. It saves a run only once.
set -euo pipefail
cd "$(dirname "$0")"
[ -f .state/active ] || { echo "No active fault."; exit 1; }
[ -f .state/t_diag ] || { echo "Run ./diagnosed.sh first."; exit 1; }
[ -f .state/t_rec ] || { echo "Run ./recovered.sh first."; exit 1; }
if [ -f .state/saved ]; then
  echo "This run is already saved in results.csv. Run ./reset.sh."
  exit 1
fi
if [ -z "$(cat .state/diagnosis.txt 2>/dev/null)" ]; then
  echo "Your diagnosis text is missing. Run ./diagnosed.sh again to enter it."
  exit 1
fi
if [ -z "$(cat .state/fix.txt 2>/dev/null)" ]; then
  echo "Your fix text is missing. Run ./recovered.sh again to enter it."
  exit 1
fi
fault=$(cat .state/answer.txt)
case "$fault" in
  benign-noise) expected="no action: the service is healthy and the ERROR lines are noise" ;;
  *)            expected="roll back to the previous good task definition revision" ;;
esac
if [ "$(cat .state/final_td)" = "$(cat .state/fault_arn)" ]; then rolled=no; else rolled=yes; fi
echo "The fault was: $fault"
echo "Correct action: $expected"
echo "Your diagnosis: $(cat .state/diagnosis.txt)"
echo "Your fix: $(cat .state/fix.txt)"
echo "Rolled back to another revision: $rolled"
echo "Diagnosis time: $(cat .state/t_diag) s, recovery time: $(cat .state/t_rec) s"
ok=""
while [ "$ok" != "y" ] && [ "$ok" != "n" ]; do
  read -r -p "Does your diagnosis name the real cause? (y/n) " ok
done
csv() { local s=${1//\"/\"\"}; printf '"%s"' "$s"; }
[ -f results.csv ] || echo "date,fault,diagnosis_seconds,recovery_seconds,correct,rolled_back,diagnosis,fix" > results.csv
printf '%s,%s,%s,%s,%s,%s,%s,%s\n' "$(date +%F)" "$fault" "$(cat .state/t_diag)" "$(cat .state/t_rec)" "$ok" "$rolled" \
  "$(csv "$(cat .state/diagnosis.txt)")" "$(csv "$(cat .state/fix.txt)")" >> results.csv
touch .state/saved
echo "Saved. Now run ./reset.sh"
