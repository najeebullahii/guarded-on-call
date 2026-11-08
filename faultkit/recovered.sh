#!/usr/bin/env bash
# Run this when you believe the patient is healthy again. It checks first.
# The first recovery time is kept. Running it again never changes it.
set -euo pipefail
cd "$(dirname "$0")"
export AWS_PROFILE="${AWS_PROFILE:-guarded}"
CLUSTER=guarded-on-call
SERVICE=guarded-on-call-patient
[ -f .state/active ] || { echo "No active fault."; exit 1; }
[ -f .state/t_diag ] || { echo "Run ./diagnosed.sh first."; exit 1; }

ask_fix() {
  read -r -p "What did you do to fix it? (or 'nothing'): " text
  printf '%s\n' "$text" > .state/fix.txt
}

if [ -f .state/t_rec ]; then
  echo "Recovery was already recorded after $(cat .state/t_rec) seconds. That time is kept."
  if [ -n "$(cat .state/fix.txt 2>/dev/null)" ]; then
    echo "Your fix text is already saved. Run ./reveal.sh."
  else
    ask_fix
  fi
  exit 0
fi

read -r desired running deployments current < <(aws ecs describe-services --cluster "$CLUSTER" --services "$SERVICE" \
  --query 'services[0].[desiredCount,runningCount,length(deployments),taskDefinition]' --output text)
task=$(aws ecs list-tasks --cluster "$CLUSTER" --service-name "$SERVICE" --desired-status RUNNING --query 'taskArns[0]' --output text)
health=none
[ "$task" != "None" ] && health=$(aws ecs describe-tasks --cluster "$CLUSTER" --tasks "$task" --query 'tasks[0].healthStatus' --output text)

fault=$(cat .state/answer.txt)
state_ok=yes
if [ "$fault" != "benign-noise" ] && [ "$current" = "$(cat .state/fault_arn)" ]; then state_ok=no; fi

if [ "$desired" = "1" ] && [ "$running" = "1" ] && [ "$deployments" = "1" ] && [ "$health" = "HEALTHY" ] && [ "$state_ok" = "yes" ]; then
  t=$(( $(date +%s) - $(cat .state/t0) ))
  echo "$t" > .state/t_rec
  echo "$current" > .state/final_td
  echo "The patient is healthy. Recovery recorded after ${t} seconds."
  ask_fix
else
  echo "Not recovered yet: desired=$desired running=$running deployments=$deployments health=$health"
  exit 1
fi
