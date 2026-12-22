# Usage: bash ~/guarded-measure.sh N     N incidents with the cloud agent; one row each in ~/guarded-measure.csv
# Times are seconds after the fault was injected. Grading rules are fixed in the build log before the first run.
cd ~/projects/guarded-on-call || exit 1
N="${1:-1}"
case "$N" in [1-9]|1[0-4]) ;; *) echo "Give a number of runs from 1 to 14."; exit 1 ;; esac
export AWS_DEFAULT_REGION=us-east-1
CSV=~/guarded-measure.csv
ALL=(crash-loop out-of-memory bad-env-var missing-image-tag failing-health-check overload benign-noise)
CL=guarded-on-call
PS=guarded-on-call-patient
AS=guarded-on-call-agents
tbl=guarded-on-call-incidents
key='{"incident_id":{"S":"service#guarded-on-call-patient"}}'

signed() { aws sts get-caller-identity >/dev/null 2>&1; }
item() { aws dynamodb get-item --table-name $tbl --key "$key" --consistent-read --query 'Item.{status:status.S,requested_at:requested_at.N,closed_at:closed_at.N}' --output json | jq -c .; }
unlock() { aws dynamodb delete-item --table-name $tbl --key "$key"; }
counts() { aws ecs describe-services --cluster $CL --services "$1" --query 'services[0].[desiredCount,runningCount]' --output text | tr '\t' ' '; }
pick() {
  for f in "${ALL[@]}"; do
    c=$(awk -F, -v f="$f" '$2==f' "$CSV" 2>/dev/null | wc -l)
    echo "${c:-0} $RANDOM $f"
  done | sort -k1,1n -k2,2n | head -1 | awk '{print $3}'
}
healthy() {
  local running deps arn td health
  read -r running deps <<< "$(aws ecs describe-services --cluster $CL --services $PS --query 'services[0].[runningCount,length(deployments)]' --output text)"
  [ "$running" = 1 ] && [ "$deps" = 1 ] || return 1
  arn=$(aws ecs list-tasks --cluster $CL --service-name $PS --query 'taskArns[0]' --output text)
  read -r td health <<< "$(aws ecs describe-tasks --cluster $CL --tasks "$arn" --query 'tasks[0].[taskDefinitionArn,healthStatus]' --output text)"
  [ "$health" = HEALTHY ] && [ "$td" != "$(cat faultkit/.state/fault_arn)" ]
}
alarms_quiet() {
  local states
  states=$(aws cloudwatch describe-alarms --alarm-name-prefix guarded-patient- --query 'MetricAlarms[].StateValue' --output text) || return 1
  case "$states" in *ALARM*) return 1 ;; esac
  return 0
}

if ! signed; then echo "Not signed in. Run awslogin on its own line, then try again."; exit 1; fi
if [ -f faultkit/.state/active ]; then echo "A fault is still marked active. Run faultkit/reset.sh --force first."; exit 1; fi
if [ "$(item)" != "null" ]; then echo "A lock item exists already. Nothing was started."; exit 1; fi
if [ "$(counts $PS)" != "0 0" ]; then echo "The patient is not at 0 0. Nothing was started."; exit 1; fi
if [ "$(counts $AS)" != "0 0" ]; then echo "The agents service is not at 0 0. Nothing was started."; exit 1; fi
if ! alarms_quiet; then echo "A patient alarm is in ALARM. Wait a few minutes and try again."; exit 1; fi
[ -f "$CSV" ] || echo "started_utc,fault,prompt,agents_revision,detected_s,approval_asked_s,approval_wait_s,closed_s,recovered_s,outcome,diagnosis,correct_diagnosis,correct_action,input_tokens,output_tokens,model_calls,tool_calls,limit_hits,agent_seconds" > "$CSV"

WORK="$(mktemp -d)"
injected=0
finish() {
  echo "--- switching off ---"
  if [ "$injected" = 1 ]; then (cd faultkit && ./reset.sh --force 2>&1 | tail -1); unlock; fi
  aws ecs update-service --cluster $CL --service $AS --desired-count 0 >/dev/null && echo "agents set to 0" || echo "WARNING: could not set the agents to 0."
  echo "lock item (expect null): $(item)"
  echo "patient (desired running): $(counts $PS) | agents: $(counts $AS)"
  rm -rf "$WORK"
}
trap 'exit 130' INT
trap finish EXIT
echo "--- switching the agents on (takes a few minutes) ---"
aws ecs update-service --cluster $CL --service $AS --desired-count 1 >/dev/null || exit 1
aws ecs wait services-stable --cluster $CL --services $AS || { echo "The agents did not become stable."; exit 1; }
sleep 20
revision=$(aws ecs describe-services --cluster $CL --services $AS --query 'services[0].taskDefinition' --output text | sed 's/.*://')

for run in $(seq 1 "$N"); do
  signed || { echo "The sign in ended. Run awslogin, then start a new batch."; exit 1; }
  fault=$(pick)
  echo
  echo "=== run $run of $N ($(date +%T)) - the fault is hidden until the run ends ==="
  injected=1
  (cd faultkit && FAULT=$fault ./inject.sh >"$WORK/inject.txt" 2>&1) || { echo "inject failed:"; sed -E 's/[0-9]{12}/ACCOUNT/g' "$WORK/inject.txt" | tail -5; exit 1; }
  t0=$(cat faultkit/.state/t0)
  started=$(date -u -d "@$t0" +%Y-%m-%dT%H:%M:%SZ)
  detected=""; closed=""; recovered=""; told=""; end_reason=""
  while :; do
    sleep 10
    now=$(item)
    status=$(echo "$now" | jq -r '.status // "none"')
    if [ -z "$detected" ] && [ "$status" != none ]; then
      detected=$(( $(echo "$now" | jq -r .requested_at) - t0 ))
      echo "$detected s | incident recorded"
    fi
    aws logs filter-log-events --log-group-name /ecs/$AS --start-time $(( t0 * 1000 )) --query 'events[].[timestamp,message]' --output json 2>/dev/null | jq -r '.[] | "\(.[0])\t\(.[1])"' > "$WORK/log.txt"
    if [ -z "$told" ] && grep -q 'approval requested' "$WORK/log.txt"; then
      printf '\a'; echo ">>> CHECK YOUR PHONE: open the push and press APPROVE."; told=1
    fi
    if [ "$status" = closed ]; then closed=$(( $(echo "$now" | jq -r .closed_at) - t0 )); break; fi
    passed=$(( $(date +%s) - t0 ))
    if [ -z "$detected" ] && [ "$passed" -gt 1200 ]; then end_reason=not_detected; break; fi
    if [ "$passed" -gt 2400 ]; then end_reason=timeout; break; fi
  done
  echo "waiting for the agent's last log lines"
  sleep 20
  aws logs filter-log-events --log-group-name /ecs/$AS --start-time $(( t0 * 1000 )) --query 'events[].[timestamp,message]' --output json 2>/dev/null | jq -r '.[] | "\(.[0])\t\(.[1])"' > "$WORK/log.txt"
  asked_ms=$(grep 'approval requested' "$WORK/log.txt" | head -1 | cut -f1)
  ok_ms=$(grep -P '\tapproved \(id' "$WORK/log.txt" | head -1 | cut -f1)
  asked=""; wait_s=""
  [ -n "$asked_ms" ] && asked=$(( asked_ms / 1000 - t0 ))
  [ -n "$asked_ms" ] && [ -n "$ok_ms" ] && wait_s=$(( (ok_ms - asked_ms) / 1000 ))
  result=$(cut -f2- "$WORK/log.txt" | grep '^{' | grep -v '"_aws"' | tail -1)
  usage=$(cut -f2- "$WORK/log.txt" | grep '"_aws"' | tail -1)
  prompt=$(grep -oE 'prompt version [A-Za-z0-9._-]+' "$WORK/log.txt" | head -1 | awk '{print $3}')
  echo "$result" | jq -e . >/dev/null 2>&1 || result=null
  echo "$usage" | jq -e . >/dev/null 2>&1 || usage=null
  outcome=$(echo "$result" | jq -r '.outcome // empty')
  [ -n "$end_reason" ] && outcome=$end_reason
  if [ "$outcome" = acted ] && [ "$fault" != benign-noise ]; then
    echo "waiting for the patient to be healthy (the same test as recovered.sh)"
    for i in $(seq 1 60); do
      if healthy; then recovered=$(( $(date +%s) - t0 )); break; fi
      sleep 10
    done
  fi
  row=$(jq -rn --arg started "$started" --arg fault "$fault" --arg prompt "$prompt" --arg rev "$revision" --arg detected "$detected" \
    --arg asked "$asked" --arg wait "$wait_s" --arg closed "$closed" --arg recovered "$recovered" --arg outcome "${outcome:-unknown}" \
    --argjson r "$result" --argjson u "$usage" '
    ($r.report.diagnosis // "") as $d
    | (if $fault == "benign-noise" then (if $d == $fault or $r.triage.trouble == false then "yes" else "no" end)
       else (if $d == $fault then "yes" else "no" end) end) as $cd
    | (if $fault == "benign-noise" then (if (["no_trouble", "no_action", "not_detected"] | index($outcome)) != null then "yes" else "no" end)
       else (if $outcome == "acted" and $recovered != "" then "yes" else "no" end) end) as $ca
    | [$started, $fault, $prompt, $rev, $detected, $asked, $wait, $closed, $recovered, $outcome, $d, $cd, $ca,
       ($u.InputTokens // ""), ($u.OutputTokens // ""), ($u.ModelCalls // ""), ($u.ToolCalls // ""), ($u.LimitHits // ""), ($u.Seconds // "")]
    | map(tostring) | join(",")')
  echo "$row" >> "$CSV"
  echo "--- run $run ---"
  paste -d= <(head -1 "$CSV" | tr ',' '\n') <(echo "$row" | tr ',' '\n') | tr '\n' ' '; echo
  (cd faultkit && ./reset.sh --force 2>&1 | tail -1)
  injected=0
  unlock
  if [ "$run" -lt "$N" ]; then
    echo "settling before the next run (a few minutes)"
    sleep 180
    for i in $(seq 1 30); do alarms_quiet && break; sleep 30; done
    unlock
    sleep 30
  fi
done
echo
echo "=== all rows so far ==="
cat "$CSV"
