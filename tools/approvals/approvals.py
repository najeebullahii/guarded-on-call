"""The approval function. It does two jobs:
1. Direct calls (IAM authorized, from trusted code): "propose" a rollback or a restart, and read the "status" of a proposal.
2. Web requests (the Lambda web address, for the phone): show a confirmation page and take the person's decision.
The approval id never appears in a link, a page or a push message. The link carries a separate token,
and the table stores only the hash of that token."""
import base64
import hashlib
import html
import json
import os
import re
import secrets
import time
import urllib.parse
import urllib.request

TABLE = os.environ.get("APPROVALS_TABLE", "")
SERVICE = os.environ.get("SERVICE", "guarded-on-call-patient")
TOPIC_PARAM = os.environ.get("NTFY_TOPIC_PARAM", "")
BASE_URL_PARAM = os.environ.get("BASE_URL_PARAM", "")
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh")
TTL_SECONDS = int(os.environ.get("TTL_SECONDS", "1800"))
PARAM_CACHE_SECONDS = 300

LABELS = {
    "rollback_service": "Roll the service back to the last verified revision",
    "restart_task": "Restart the tasks on the same revision",
}
ID_RE = re.compile(r"[A-Za-z0-9_-]{43}")
PATH_RE = re.compile(r"/d/([A-Za-z0-9_-]{43})")
TOPIC_RE = re.compile(r"[A-Za-z0-9_-]{20,64}")  # long enough that nobody can guess it
ACCOUNT_RE = re.compile(r"\b\d{12}\b")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

_clients = {}
_params = {}


def client(name):
    # boto3 is imported only when needed, so the unit tests run without it.
    if name not in _clients:
        import boto3

        _clients[name] = boto3.client(name)
    return _clients[name]


def parameter(name):
    cached = _params.get(name)
    if cached and time.time() - cached[1] < PARAM_CACHE_SECONDS:
        return cached[0]
    value = client("ssm").get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]
    _params[name] = (value, time.time())
    return value


def clean(text, limit=200):
    """Make text safe to store, log and show: no account number, one line, short."""
    text = ACCOUNT_RE.sub("ACCOUNT", str(text))
    text = text.replace("\r", " ").replace("\n", " ")
    text = CONTROL_RE.sub(" ", text)
    return text[:limit] + "..." if len(text) > limit else text


def _s(value):
    return {"S": value}


def _n(value):
    return {"N": str(int(value))}


def _get(key):
    response = client("dynamodb").get_item(TableName=TABLE, Key={"approval_id": _s(key)}, ConsistentRead=True)
    raw = response.get("Item")
    if not raw:
        return None
    item = {}
    for name, typed in raw.items():
        kind, value = next(iter(typed.items()))
        item[name] = int(value) if kind == "N" else value
    return item


def _post(url, headers, data):
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=8) as response:
        return response.status


def _error_code(exc):
    response = getattr(exc, "response", None)
    return str(response.get("Error", {}).get("Code", "")) if isinstance(response, dict) else ""


# ---------- direct calls: propose and status ----------

def send_push(action, reason, link, seconds):
    topic = parameter(TOPIC_PARAM)
    if not TOPIC_RE.fullmatch(topic):
        raise ValueError("the topic parameter does not look like a topic")
    minutes = max(1, seconds // 60)
    body = f"{LABELS[action]}.\nReason: {reason}\nValid for {minutes} minutes. Open the link to decide."
    headers = {"Title": "Approval needed", "Click": link, "Priority": "high", "Tags": "warning"}
    if _post(f"{NTFY_SERVER}/{topic}", headers, body.encode("utf-8")) != 200:
        raise RuntimeError("the push was not accepted")


def propose(event):
    if not TABLE:
        return {"ok": False, "error": "approvals are not configured"}
    action = event.get("action")
    if action not in LABELS:
        return {"ok": False, "error": "action not allowed"}
    if str(event.get("service", SERVICE)).strip() != SERVICE:
        return {"ok": False, "error": "service not allowed"}
    raw = event.get("reason")
    reason = clean(raw) if isinstance(raw, str) else ""
    if not reason.strip():
        return {"ok": False, "error": "a reason is required"}
    approval_id, token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    now = int(time.time())
    expires = now + TTL_SECONDS
    decision_key = "d#" + hashlib.sha256(token.encode()).hexdigest()
    try:
        client("dynamodb").transact_write_items(TransactItems=[
            {"Put": {"TableName": TABLE, "ConditionExpression": "attribute_not_exists(approval_id)",
                     "Item": {"approval_id": _s(approval_id), "item_type": _s("approval"), "action": _s(action),
                              "service": _s(SERVICE), "reason": _s(reason), "status": _s("pending"),
                              "created_at": _n(now), "expires_at": _n(expires)}}},
            {"Put": {"TableName": TABLE, "ConditionExpression": "attribute_not_exists(approval_id)",
                     "Item": {"approval_id": _s(decision_key), "item_type": _s("decision"),
                              "target": _s(approval_id), "used": {"BOOL": False}, "expires_at": _n(expires)}}},
        ])
    except Exception as exc:
        print(f"propose could not store: {type(exc).__name__}")
        return {"ok": False, "error": "could not store the proposal"}
    try:
        link = parameter(BASE_URL_PARAM).rstrip("/") + "/d/" + token
        send_push(action, reason, link, expires - now)
    except Exception as exc:  # the details may hold the link, so only the type is logged
        print(f"propose push failed: {type(exc).__name__}")
        return {"ok": False, "error": "the notification failed"}
    print(json.dumps({"audit": "propose", "action": action, "reason": reason,
                      "approval": approval_id[:8], "expires_at": expires}))
    return {"ok": True, "approval_id": approval_id, "expires_at": expires}


def status(event):
    if not TABLE:
        return {"ok": False, "error": "approvals are not configured"}
    approval_id = event.get("approval_id")
    if not isinstance(approval_id, str) or not ID_RE.fullmatch(approval_id):
        return {"ok": False, "error": "a valid approval_id is required"}
    item = _get(approval_id)
    if item is None or item.get("item_type") != "approval":
        return {"ok": True, "status": "expired"}
    state = item["status"]
    if state == "pending" and item["expires_at"] <= int(time.time()):
        state = "expired"
    return {"ok": True, "status": state, "expires_at": item["expires_at"]}


# ---------- web requests: the confirmation page and the decision ----------

HEADERS = {
    "Content-Type": "text/html; charset=utf-8",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
}
STYLE = ("body{font-family:system-ui,sans-serif;margin:0;padding:24px;max-width:480px}"
         "h1{font-size:1.4rem}button{font-size:1.1rem;padding:14px 22px;margin:8px 8px 8px 0}")


def _html(code, heading, content):
    page = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<title>{html.escape(heading)}</title><style>{STYLE}</style></head>"
            f"<body><h1>{html.escape(heading)}</h1>{content}</body></html>")
    return {"statusCode": code, "headers": dict(HEADERS), "body": page}


def _invalid():
    return _html(404, "Link not valid", "<p>This link is not valid, or it has expired, or it was already used.</p>")


def _ask(approval):
    minutes = max(1, (approval["expires_at"] - int(time.time())) // 60)
    content = (f"<p><b>{html.escape(LABELS[approval['action']])}</b></p>"
               f"<p>Service: {html.escape(approval['service'])}</p>"
               f"<p>Reason: {html.escape(approval['reason'])}</p>"
               f"<p>Valid for about {minutes} more minutes.</p>"
               "<form method=\"post\"><button name=\"decision\" value=\"approve\">Approve</button>"
               "<button name=\"decision\" value=\"deny\">Deny</button></form>")
    return _html(200, "Approval needed", content)


def _form(event):
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8", "replace")
    return {k: v[0] for k, v in urllib.parse.parse_qs(body[:1000]).items()}


def web(event):
    method = event.get("requestContext", {}).get("http", {}).get("method", "")
    match = PATH_RE.fullmatch(str(event.get("rawPath", "")))
    if not TABLE or not match or method not in ("GET", "HEAD", "POST"):
        return _invalid()
    decision_key = "d#" + hashlib.sha256(match.group(1).encode()).hexdigest()
    now = int(time.time())
    decision = _get(decision_key)
    if not decision or decision.get("used") is not False or decision["expires_at"] <= now:
        return _invalid()
    approval = _get(decision["target"])
    if not approval or approval["status"] != "pending" or approval["expires_at"] <= now:
        return _invalid()
    if method in ("GET", "HEAD"):
        return _ask(approval)
    choice = _form(event).get("decision")
    if choice not in ("approve", "deny"):
        return _html(400, "Unknown choice", "<p>Nothing was decided.</p>")
    new = "approved" if choice == "approve" else "denied"
    try:
        client("dynamodb").transact_write_items(TransactItems=[
            {"Update": {"TableName": TABLE, "Key": {"approval_id": _s(decision_key)},
                        "UpdateExpression": "SET #u = :true, used_at = :now",
                        "ConditionExpression": "#u = :false AND expires_at > :now",
                        "ExpressionAttributeNames": {"#u": "used"},
                        "ExpressionAttributeValues": {":true": {"BOOL": True}, ":false": {"BOOL": False},
                                                      ":now": _n(now)}}},
            {"Update": {"TableName": TABLE, "Key": {"approval_id": _s(decision["target"])},
                        "UpdateExpression": "SET #st = :new, decided_at = :now",
                        "ConditionExpression": "#st = :pending AND expires_at > :now",
                        "ExpressionAttributeNames": {"#st": "status"},
                        "ExpressionAttributeValues": {":new": _s(new), ":pending": _s("pending"),
                                                      ":now": _n(now)}}},
        ])
    except Exception as exc:
        if _error_code(exc) == "TransactionCanceledException":
            return _invalid()
        print(f"decision failed: {type(exc).__name__}")
        return _html(500, "Something went wrong", "<p>Nothing was decided. Try again.</p>")
    print(json.dumps({"audit": "decision", "decision": new, "approval": decision["target"][:8]}))
    if new == "approved":
        return _html(200, "Approved", "<p>The approval was recorded. You can close this page.</p>")
    return _html(200, "Denied", "<p>Nothing will change. You can close this page.</p>")


def lambda_handler(event, context):
    if not isinstance(event, dict):
        return {"ok": False, "error": "bad request"}
    if "requestContext" in event:
        return web(event)
    operation = event.get("op")
    if operation == "propose":
        return propose(event)
    if operation == "status":
        return status(event)
    return {"ok": False, "error": "unknown operation"}
