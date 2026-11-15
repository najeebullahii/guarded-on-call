"""Shared helpers for the two write tools. Fixed to one cluster and one service."""
import json
import os
import re

CLUSTER = os.environ.get("CLUSTER", "guarded-on-call")
SERVICE = os.environ.get("SERVICE", "guarded-on-call-patient")
FAMILY = os.environ.get("FAMILY", "guarded-on-call-patient")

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


def run(event, context, tool, action):
    if tool_name(context) != tool:
        return {"ok": False, "error": "unknown tool"}
    args = event if isinstance(event, dict) else {}
    reason, error = check_request(args)
    if error:
        audit(tool, allowed=False, error=error["error"])
        return error
    try:
        return action(reason)
    except Exception as exc:  # the model gets the type only, the details stay in our logs
        print(f"{tool} failed: {type(exc).__name__}: {exc}")
        return {"ok": False, "error": f"{tool} failed ({type(exc).__name__})"}
