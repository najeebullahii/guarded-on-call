#!/usr/bin/env bash
# Puts the patient back on the good revision and switches it off
set -euo pipefail
cd "$(dirname "$0")"
export AWS_PROFILE="${AWS_PROFILE:-guarded}"
CLUSTER=guarded-on-call
SERVICE=guarded-on-call-patient
[ -f .state/base_arn ] || { echo "Nothing to reset."; exit 0; }
if [ -f .state/active ] && [ ! -f .state/saved ] && [ "${1:-}" != "--force" ]; then
  echo "The result of this run is not saved yet. Run ./reveal.sh first, or ./reset.sh --force to abort the run."
  exit 1
fi
aws ecs update-service --cluster "$CLUSTER" --service "$SERVICE" --task-definition "$(cat .state/base_arn)" --desired-count 0 > /dev/null
[ -f .state/fault_arn ] && aws ecs deregister-task-definition --task-definition "$(cat .state/fault_arn)" > /dev/null || true
rm -f .state/active .state/saved .state/t0 .state/t_diag .state/t_rec .state/answer.txt .state/diagnosis.txt .state/fix.txt .state/fault_arn
echo "Reset: the patient is on its good revision and switched off."
