"""The starter. DynamoDB streams call it for changes of the incidents table. For each record whose new status is
"requested" it sends ONE wake up to the hosted agents (AgentCore Runtime). The call carries nothing from the item:
the runtime reads the item from the table itself, claims it with one conditional update, runs the agents and
closes it. So nothing inside an incident can reach the runtime through this function."""
import hashlib
import json
import os

RUNTIME_ARN = os.environ.get("AGENT_RUNTIME_ARN", "")
WAKE_PAYLOAD = b'{"wake": true}'
WANTED_STATUS = "requested"

_clients = {}


def client(name):
    # boto3 is imported only when needed, so the unit tests run without it.
    if name not in _clients:
        import boto3

        _clients[name] = boto3.client(name)
    return _clients[name]


def _text(image, key):
    value = image.get(key) if isinstance(image, dict) else None
    if not isinstance(value, dict):
        return ""
    return str(value.get("S") or value.get("N") or "")


def wanted(record):
    """Return (incident_id, requested_at) when the record asks for an investigation, else None."""
    if not isinstance(record, dict) or record.get("eventName") not in ("INSERT", "MODIFY"):
        return None
    data = record.get("dynamodb")
    image = data.get("NewImage") if isinstance(data, dict) else None
    if not isinstance(image, dict) or _text(image, "status") != WANTED_STATUS:
        return None
    incident_id = _text(image, "incident_id")
    if not incident_id:
        return None
    return incident_id, _text(image, "requested_at") or "0"


def session_id(incident_id, requested_at):
    """At least 33 characters (the minimum of AgentCore); the same for the same request, so a retry reuses it."""
    digest = hashlib.sha256((incident_id + ":" + requested_at).encode("utf-8")).hexdigest()
    return "incident-" + digest[:40]


def wake(sid):
    response = client("bedrock-agentcore").invoke_agent_runtime(
        agentRuntimeArn=RUNTIME_ARN,
        runtimeSessionId=sid,
        contentType="application/json",
        accept="application/json",
        payload=WAKE_PAYLOAD,
    )
    if not isinstance(response, dict):
        return None
    body = response.get("response")
    if body is not None and hasattr(body, "read"):
        try:
            body.read(2000)
        finally:
            if hasattr(body, "close"):
                body.close()
    return response.get("statusCode")


def lambda_handler(event, context):
    if not RUNTIME_ARN:
        raise RuntimeError("AGENT_RUNTIME_ARN is not set")
    records = event.get("Records") if isinstance(event, dict) else None
    woken = ignored = 0
    for record in records if isinstance(records, list) else []:
        found = wanted(record)
        if found is None:
            ignored += 1
            continue
        sid = session_id(*found)
        try:
            status = wake(sid)
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({"wake_failed": True, "error_type": type(exc).__name__}))
            raise
        print(json.dumps({"woken": True, "session": sid[:20], "http_status": status}))
        woken += 1
    return {"ok": True, "woken": woken, "ignored": ignored}
