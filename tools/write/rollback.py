"""Tool: rollback_service. Moves the patient service to the newest EARLIER revision
that the pipeline marked as verified. The caller cannot choose the revision."""
from common import CLUSTER, FAMILY, SERVICE, audit, client, run


def _revision(arn):
    return int(arn.rsplit(":", 1)[1])


def _is_verified(task_definition, tags):
    image = task_definition["containerDefinitions"][0].get("image", "")
    if "@sha256:" not in image:
        return False
    return tags.get("cosign-verified-digest") == image.split("@", 1)[1]


def _short(image):
    name = image.split("/", 1)[1] if "/" in image else image
    repo, _, digest = name.partition("@sha256:")
    return f"{repo}@sha256:{digest[:12]}" if digest else name


def _rollback(reason):
    ecs = client("ecs")
    services = ecs.describe_services(cluster=CLUSTER, services=[SERVICE]).get("services", [])
    if not services:
        audit("rollback_service", allowed=False, reason=reason, error="service not found")
        return {"ok": False, "error": "service not found"}
    current = _revision(services[0]["taskDefinition"])
    arns = ecs.list_task_definitions(
        familyPrefix=FAMILY, status="ACTIVE", sort="DESC", maxResults=100
    ).get("taskDefinitionArns", [])
    for arn in arns:
        if arn.split("/")[-1].rsplit(":", 1)[0] != FAMILY or _revision(arn) >= current:
            continue
        described = ecs.describe_task_definition(taskDefinition=arn, include=["TAGS"])
        tags = {t["key"]: t["value"] for t in described.get("tags", [])}
        if _is_verified(described["taskDefinition"], tags):
            ecs.update_service(cluster=CLUSTER, service=SERVICE, taskDefinition=arn)
            target = _revision(arn)
            audit("rollback_service", allowed=True, reason=reason, from_revision=current, to_revision=target)
            image = described["taskDefinition"]["containerDefinitions"][0]["image"]
            return {
                "ok": True,
                "from_revision": current,
                "to_revision": target,
                "image": _short(image),
                "note": "The service is moving to the earlier verified revision. Check its state again in a minute.",
            }
    audit("rollback_service", allowed=False, reason=reason, error="no earlier verified revision")
    return {"ok": False, "error": "no earlier revision verified by the pipeline"}


def lambda_handler(event, context):
    return run(event, context, "rollback_service", _rollback)
