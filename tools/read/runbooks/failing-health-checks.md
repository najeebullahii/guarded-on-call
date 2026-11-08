# Runbook: health checks fail

Symptoms
- Events say a task failed container health checks and was stopped.
- Logs show the health endpoint answering with an error code.
- Tasks are replaced again and again.

What to check
1. get_recent_logs with the filter "health": which task answers with which status.
2. get_service_state: are the failing tasks all on the newest revision, while an older task still answers normally?
3. list_revisions: what changed in the newest revision.

Usual fix
- If only the newest revision fails and the previous one was healthy, roll back to the previous good revision.
- A restart repeats the same failure when the cause is in the revision.
