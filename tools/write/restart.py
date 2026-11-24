"""Tool: restart_task. Starts a fresh deployment of the SAME revision, so the tasks restart."""
from common import CLUSTER, SERVICE, audit, client, run


def _restart(reason):
    ecs = client("ecs")
    services = ecs.describe_services(cluster=CLUSTER, services=[SERVICE]).get("services", [])
    if not services:
        audit("restart_task", allowed=False, reason=reason, error="service not found")
        return {"ok": False, "error": "service not found"}
    if services[0].get("desiredCount", 0) < 1:
        audit("restart_task", allowed=False, reason=reason, error="service is switched off")
        return {"ok": False, "error": "the service is switched off, nothing to restart"}
    ecs.update_service(cluster=CLUSTER, service=SERVICE, forceNewDeployment=True)
    audit("restart_task", allowed=True, reason=reason)
    return {"ok": True, "note": "A new deployment of the same revision was started. Check the state again in a minute."}


def lambda_handler(event, context):
    return run(event, context, "restart_task", _restart)
