#!/usr/bin/env bash
# Injects one fault into the patient service. Does NOT print which one.
set -euo pipefail
cd "$(dirname "$0")"
export AWS_PROFILE="${AWS_PROFILE:-guarded}"
CLUSTER=guarded-on-call
SERVICE=guarded-on-call-patient
mkdir -p .state

if [ -f .state/active ]; then
  echo "A fault is still active. Run ./reveal.sh, then ./reset.sh first."
  exit 1
fi

all=(crash-loop out-of-memory bad-env-var missing-image-tag failing-health-check overload benign-noise)
todo=()
for f in "${all[@]}"; do
  grep -q ",$f," results.csv 2>/dev/null || todo+=("$f")
done
[ ${#todo[@]} -eq 0 ] && todo=("${all[@]}")
fault="${FAULT:-${todo[RANDOM % ${#todo[@]}]}}"

base_arn=$(aws ecs describe-services --cluster "$CLUSTER" --services "$SERVICE" --query 'services[0].taskDefinition' --output text)
echo "$base_arn" > .state/base_arn
aws ecs describe-task-definition --task-definition "$base_arn" --query taskDefinition > .state/base.json

def='def setenv(n;v): .containerDefinitions[0].environment |= map(if .name==n then .value=v else . end);'
case "$fault" in
  crash-loop)           prog="$def setenv(\"FAULT_MODE\";\"crash\")" ;;
  out-of-memory)        prog="$def setenv(\"FAULT_MODE\";\"oom\")" ;;
  failing-health-check) prog="$def setenv(\"FAULT_MODE\";\"unhealthy\")" ;;
  overload)             prog="$def setenv(\"FAULT_MODE\";\"cpu\")" ;;
  benign-noise)         prog="$def setenv(\"FAULT_MODE\";\"noisy\")" ;;
  bad-env-var)          prog='.containerDefinitions[0].environment |= map(select(.name != "DATABASE_URL"))' ;;
  missing-image-tag)    prog='.containerDefinitions[0].image = ((.containerDefinitions[0].image | split("@")[0]) + ":release-9999")' ;;
  *) echo "unknown fault"; exit 1 ;;
esac

jq "$prog | del(.taskDefinitionArn,.revision,.status,.requiresAttributes,.compatibilities,.registeredAt,.registeredBy)" \
  .state/base.json > .state/fault.json
new_arn=$(aws ecs register-task-definition --cli-input-json file://.state/fault.json --query taskDefinition.taskDefinitionArn --output text)
echo "$new_arn" > .state/fault_arn
aws ecs update-service --cluster "$CLUSTER" --service "$SERVICE" --task-definition "$new_arn" --desired-count 1 > /dev/null

echo "$fault" > .state/answer.txt
date +%s > .state/t0
touch .state/active
echo "A fault was injected at $(date +%T). Start your clock."
echo "Service: $SERVICE, cluster: $CLUSTER. Diagnose it, fix it, then use ./diagnosed.sh and ./recovered.sh."
