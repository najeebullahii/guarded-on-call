"""The incident table for the runner (Stage 8, part D2). One lock item for the service, written by the dispatcher.

The runner takes the item with ONE conditional update (requested to running) so that only one runner works on an
incident, and closes it when it is done. The item is NEVER deleted: its own expiry ends the lock, which also stops
a late alarm from opening a second incident for the same fault right after the first one closed."""
import time

SERVICE = "guarded-on-call-patient"
REQUESTED, RUNNING, CLOSED = "requested", "running", "closed"


def key(service=SERVICE):
    return {"incident_id": {"S": "service#" + service}}


def _error_code(exc):
    response = getattr(exc, "response", None)
    return str(response.get("Error", {}).get("Code", "")) if isinstance(response, dict) else ""


def get_incident(client, table, service=SERVICE):
    """The incident item as a plain dictionary, or None."""
    item = client.get_item(TableName=table, Key=key(service), ConsistentRead=True).get("Item")
    if not item:
        return None
    plain = {}
    for name, typed in item.items():
        kind, value = next(iter(typed.items()))
        plain[name] = int(value) if kind == "N" else value
    return plain


def _update(client, table, service, **kwargs):
    try:
        client.update_item(TableName=table, Key=key(service), **kwargs)
    except Exception as exc:  # noqa: BLE001
        if _error_code(exc) == "ConditionalCheckFailedException":
            return False
        raise
    return True


def claim(client, table, now, service=SERVICE):
    """requested to running, only if the lock is still alive. False when someone else took it."""
    return _update(
        client, table, service,
        UpdateExpression="SET #s = :running, started_at = :now",
        ConditionExpression="#s = :requested AND expires_at > :now",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":running": {"S": RUNNING}, ":requested": {"S": REQUESTED}, ":now": {"N": str(int(now))}},
    )


def close(client, table, outcome, now, service=SERVICE):
    """running to closed, with the outcome. The expiry is not touched, and the item is not deleted."""
    return _update(
        client, table, service,
        UpdateExpression="SET #s = :closed, #o = :outcome, closed_at = :now",
        ConditionExpression="#s = :running",
        ExpressionAttributeNames={"#s": "status", "#o": "outcome"},
        ExpressionAttributeValues={":closed": {"S": CLOSED}, ":running": {"S": RUNNING}, ":outcome": {"S": str(outcome)[:100]},
                                   ":now": {"N": str(int(now))}},
    )


def work_once(client, table, handler, now=time.time, service=SERVICE):
    """Take a waiting incident, run the handler, close the incident. Returns the outcome, or None when nothing waits."""
    incident = get_incident(client, table, service)
    if not incident or incident.get("status") != REQUESTED or incident.get("expires_at", 0) <= int(now()):
        return None
    if not claim(client, table, now(), service):
        return None
    try:
        result = handler(incident)
        outcome = str(result.get("outcome", "unknown")) if isinstance(result, dict) else "unknown"
    except Exception as err:  # noqa: BLE001
        outcome = "error:" + type(err).__name__
    close(client, table, outcome, now(), service)
    return outcome


def watch(client, table, handler, poll_seconds=10, rounds=None, sleep=time.sleep, now=time.time, service=SERVICE, log=print):
    """Poll for waiting incidents. `rounds` limits the number of polls (None means forever)."""
    count = 0
    while rounds is None or count < rounds:
        outcome = work_once(client, table, handler, now, service)
        if outcome is not None:
            log("incident closed: " + outcome)
        count += 1
        if rounds is None or count < rounds:
            sleep(poll_seconds)
