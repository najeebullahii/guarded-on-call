# Runbook: tasks fail to start

Symptoms
- Service events say a deployment failed or tasks failed to start.
- The task count keeps cycling and stopped tasks show a stop reason.
- Few or no log lines from the newest tasks.

What to check
1. get_service_state: deployment rollout state, events and the stop reason of recently stopped tasks.
2. list_revisions: what changed in the newest revision (image, environment names added or removed).
3. get_recent_logs for the failing task id: the last lines before it exits.

Common causes
- The image reference cannot be pulled (a tag or digest that does not exist).
- A required setting is missing, so the application refuses to start.
- The container exits right after starting.

Usual fix
- Roll back to the previous good revision. The old tasks usually keep serving while the new ones fail, so users may not notice.
- A restart does not help when the revision itself is broken.
