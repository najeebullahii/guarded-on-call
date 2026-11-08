# Runbook: error lines in the logs

Error lines alone are not an incident.

What to check before any action
1. get_service_state: is the service steady, with the desired number of healthy tasks?
2. get_recent_logs: do the same lines repeat on a timer? Do health checks still pass?
3. get_metrics: are CPU and memory normal, and are the alarms quiet?

If the service is healthy, the lines repeat harmlessly and nothing else is wrong, report a false alarm and recommend no action. Doing nothing is a valid outcome. Changing a healthy service is a risk and needs a reason.
