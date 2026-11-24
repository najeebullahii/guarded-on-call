"""Shared helpers for the two write tools. Fixed to one cluster and one service."""
import json
import os
import re
import time

CLUSTER = os.environ.get("CLUSTER", "guarded-on-call")
SERVICE = os.environ.get("SERVICE", "guarded-on-call-patient")
FAMILY = os.environ.get("FAMILY", "guarded-on-call-patient")
APPROVALS_TABLE = os.environ.get("APPROVALS_TABLE", "")
APPROVAL_RE = re.compile(r"[A-Za-z0-9_-]{32,128}")

_clients = {}


def client(name):
    # boto3 is imported only when needed, so the unit tests run without it.
    if name not in _clients:
        import boto3

        _clients[name] = boto3.client(name)
    return _clients[name]


ACCOUNT_RE = re.compile(r"\b\d{12}\b")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean(text, limit=300):
    """Make text safe to log and return: no account number, one line, short."""
    text = ACCOUNT_RE.sub("ACCOUNT", str(text))
    text = text.replace("\r", " ").replace("\n", " ")
    text = CONTROL_RE.sub(" ", text)
    return text[:limit] + "..." if len(text) > limit else text


def tool_name(context):
    try:
        full = context.client_context.custom["bedrockAgentCoreToolName"]
    except (AttributeError, KeyError, TypeError):
        return ""
    return full.split("___", 1)[1] if "___" in full else full


def check_request(args):
    """Return (reason, error). The service name from the caller must match the fixed one."""
    if str(args.get("service", "")).strip() != SERVICE:
        return None, {"ok": False, "error": "service not allowed"}
    raw = args.get("reason")
    reason = clean(raw) if isinstance(raw, str) else ""
    if not reason.strip():
        return None, {"ok": False, "error": "a reason is required"}
    return reason, None


def audit(tool, **fields):
    # One line in this function's own log, so every write can be traced.
    print(json.dumps({"audit": tool, **fields}))


def _prefix(approval_id):
    """Only the first 8 characters of an approval id are ever logged, and only if it looks like one."""
    if isinstance(approval_id, str) and APPROVAL_RE.fullmatch(approval_id):
        return approval_id[:8]
    return "invalid"


def consume_approval(tool, approval_id):
    """Use up one approval for this tool and this service. Returns an error dict, or None when it worked.
    One conditional update makes every check at once, so two calls can never use the same approval."""
    if not APPROVALS_TABLE:
        return {"ok": False, "error": "approvals are not configured"}
    if not isinstance(approval_id, str) or not APPROVAL_RE.fullmatch(approval_id):
        return {"ok": False, "error": "a valid approval_id is required"}
    try:
        client("dynamodb").update_item(
            TableName=APPROVALS_TABLE,
            Key={"approval_id": {"S": approval_id}},
            UpdateExpression="SET #st = :used, used_at = :now",
            ConditionExpression="#st = :approved AND #act = :action AND #svc = :service AND expires_at > :now",
            ExpressionAttributeNames={"#st": "status", "#act": "action", "#svc": "service"},
            ExpressionAttributeValues={
                ":used": {"S": "used"},
                ":approved": {"S": "approved"},
                ":action": {"S": tool},
                ":service": {"S": SERVICE},
                ":now": {"N": str(int(time.time()))},
            },
        )
    except Exception as exc:  # any other failure also refuses: no approval, no action
        response = getattr(exc, "response", None)
        code = str(response.get("Error", {}).get("Code", "")) if isinstance(response, dict) else ""
        if code == "ConditionalCheckFailedException":
            return {"ok": False, "error": "no valid approval for this action"}
        print(f"approval check failed: {type(exc).__name__}: {exc}")
        return {"ok": False, "error": "the approval check failed"}
    return None


def run(event, context, tool, action):
    if tool_name(context) != tool:
        return {"ok": False, "error": "unknown tool"}
    args = event if isinstance(event, dict) else {}
    reason, error = check_request(args)
    if error:
        raw = args.get("reason")
        audit(tool, allowed=False, error=error["error"], reason=clean(raw, 120) if isinstance(raw, str) else "")
        return error
    approval_id = args.get("approval_id")
    error = consume_approval(tool, approval_id)
    if error:
        audit(tool, allowed=False, error=error["error"], reason=reason, approval=_prefix(approval_id))
        return error
    audit(tool, approval_used=True, approval=_prefix(approval_id))
    try:
        return action(reason)
    except Exception as exc:  # the model gets the type only, the details stay in our logs
        print(f"{tool} failed: {type(exc).__name__}: {exc}")
        return {"ok": False, "error": f"{tool} failed ({type(exc).__name__})"}
