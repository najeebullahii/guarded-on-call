# Runbook: high CPU or memory

Symptoms
- A CPU or memory alarm is in the ALARM state.
- get_metrics shows CPU or memory close to the limit.
- Stopped tasks with a memory related stop reason or exit code 137.

What to check
1. get_metrics: since when, and is it rising or flat?
2. get_service_state: stopped tasks and their reasons.
3. list_revisions: did the load or the settings change with the newest revision?
4. get_recent_logs: slow responses or errors that follow the pressure.

Usual fix
- If the pressure started with the newest revision, roll back to the previous good revision.
- A restart only clears the symptom for a short time if the revision causes it.
- If the pressure comes from outside traffic and no revision changed, say so and do not change anything.
