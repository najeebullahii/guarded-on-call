"""The dispatcher. EventBridge calls it for ECS events and alarm changes of the patient service.
It decides whether an event is an early sign of a failing service, and it starts at most ONE investigation
for each incident: the first sign takes a lock (one conditional write) and records a request, and later signs
inside the lifetime of the lock change nothing.
Event text is data, never instructions: it is cleaned, cut short and only stored, never obeyed."""
import json
import os
import re
import time

TABLE = os.environ.get("INCIDENTS_TABLE", "")
SERVICE = os.environ.get("SERVICE", "guarded-on-call-patient")
CLUSTER = os.environ.get("CLUSTER", "guarded-on-call")
ALARM_PREFIX = os.environ.get("ALARM_PREFIX", "guarded-patient-")
LOCK_SECONDS = int(os.environ.get("LOCK_SECONDS", "1800"))

ACCOUNT_RE = re.compile(r"\b\d{12}\b")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
HEALTH_REASON = "Task failed container health checks"

_clients = {}


def client(name):
    # boto3 is imported only when needed, so the unit tests run without it.
    if name not in _clients:
        import boto3

        _clients[name] = boto3.client(name)
    return _clients[name]


def now():
    return int(time.time())


def clean(text, limit=200):
    """Make text safe to store and log: no account number, one line, short."""
    text = ACCOUNT_RE.sub("ACCOUNT", str(text))
    text = text.replace("\r", " ").replace("\n", " ")
    text = CONTROL_RE.sub(" ", text)
    return text[:limit] + "..." if len(text) > limit else text


def _error_code(exc):
    response = getattr(exc, "response", None)
    return str(response.get("Error", {}).get("Code", "")) if isinstance(response, dict) else ""


def _our_cluster(detail):
    return str(detail.get("clusterArn", "")).endswith("/" + CLUSTER)


def _our_service(kind, event, detail):
    """The cluster also holds the agents' service: only the events of the watched service count.
    A task event names its service in detail.group; the other two name it in the event's resources."""
    if kind == "ECS Task State Change":
        return detail.get("group") == "service:" + SERVICE
    resources = event.get("resources")
    wanted = ":service/" + CLUSTER + "/" + SERVICE
    return isinstance(resources, list) and any(str(item).endswith(wanted) for item in resources)


def _signal(label, reason, event):
    return {"label": clean(label, 100), "reason": clean(reason), "event_time": clean(event.get("time", ""), 40)}


def classify(event):
    """Return a short description of the early sign, or None when the event is not one."""
    if not isinstance(event, dict):
        return None
    detail = event.get("detail")
    if not isinstance(detail, dict):
        return None
    kind = event.get("detail-type")
    source = event.get("source")
    if source == "aws.cloudwatch" and kind == "CloudWatch Alarm State Change":
        name = str(detail.get("alarmName", ""))
        state = detail.get("state") if isinstance(detail.get("state"), dict) else {}
        if name.startswith(ALARM_PREFIX) and state.get("value") == "ALARM":
            return _signal("alarm:" + name, state.get("reason", ""), event)
        return None
    if source != "aws.ecs" or not _our_cluster(detail):
        return None
    if not _our_service(kind, event, detail):
        return None
    if kind == "ECS Service Action":
        if detail.get("eventType") in ("WARN", "ERROR"):
            return _signal("service_action:" + str(detail.get("eventName", "unknown")), detail.get("reason", ""), event)
    elif kind == "ECS Deployment State Change":
        if detail.get("eventName") == "SERVICE_DEPLOYMENT_FAILED":
            return _signal("deployment_failed", detail.get("reason", ""), event)
    elif kind == "ECS Task State Change":
        if detail.get("desiredStatus") == "STOPPED":
            if detail.get("stopCode") == "EssentialContainerExited":
                return _signal("task_exited", detail.get("stoppedReason", ""), event)
            if str(detail.get("stoppedReason", "")).startswith(HEALTH_REASON):
                return _signal("task_health_check_failed", detail.get("stoppedReason", ""), event)
    return None


def take_lock(signal):
    """ONE conditional write: it succeeds only if there is no live lock for the service."""
    now_value = now()
    item = {
        "incident_id": {"S": "service#" + SERVICE},
        "status": {"S": "requested"},
        "signal": {"S": signal["label"]},
        "reason": {"S": signal["reason"]},
        "event_time": {"S": signal["event_time"]},
        "requested_at": {"N": str(now_value)},
        "expires_at": {"N": str(now_value + LOCK_SECONDS)},
    }
    try:
        client("dynamodb").put_item(
            TableName=TABLE,
            Item=item,
            ConditionExpression="attribute_not_exists(incident_id) OR expires_at < :now",
            ExpressionAttributeValues={":now": {"N": str(now_value)}},
        )
    except Exception as exc:  # noqa: BLE001
        if _error_code(exc) == "ConditionalCheckFailedException":
            return False
        raise
    return True


def lambda_handler(event, context):
    signal = classify(event)
    if signal is None:
        print(json.dumps({"ignored": True}))
        return {"ok": True, "started": False, "ignored": True}
    started = take_lock(signal)
    print(json.dumps({"signal": signal["label"], "started": started}))
    return {"ok": True, "started": started, "signal": signal["label"]}
