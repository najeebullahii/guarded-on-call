"""The approval gate (Stage 8, part D1). TRUSTED code that stands between the Fixer agent and the write tools.

The model may ask for a write tool, but it never holds the approval:
- the gate asks the approval function (`propose`), which sends a push to the person's phone;
- the gate waits and polls `status`; only the exact status "approved" lets the call through;
- the gate writes the approval id into the call itself, overwriting anything the model typed, and fixes the service;
- on denied, expired, an error or a timeout the call is cancelled with a fixed text.
The model never sees the approval id, the link or the token, and no text from a tool result or from the model
is ever read as an answer. The only input to the decision is the reply of the approval function."""
import json
import re
import time

WRITE_TOOLS = {"rollback": "rollback_service", "restart": "restart_task"}
WRITE_NAMES = frozenset(WRITE_TOOLS.values())
ID_RE = re.compile(r"[A-Za-z0-9_-]{43}")
ACCOUNT_RE = re.compile(r"\b\d{12}\b")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

NOT_ALLOWED = "This action is not part of the plan. Do not try again. Report that no action was taken."
NOT_APPROVED = "The person did not approve this action. Do not try again. Report that no action was taken."


def clean(text, limit=200):
    text = ACCOUNT_RE.sub("ACCOUNT", str(text))
    text = text.replace("\r", " ").replace("\n", " ")
    text = CONTROL_RE.sub(" ", text)
    return text[:limit] + "..." if len(text) > limit else text


def lambda_invoker(client, function_name="guarded-approvals"):
    """Build the `invoke(payload) -> dict` function from a boto3 Lambda client."""

    def invoke(payload):
        response = client.invoke(FunctionName=function_name, Payload=json.dumps(payload).encode())
        if response.get("FunctionError"):
            raise RuntimeError("the approval function failed")
        return json.loads(response["Payload"].read())

    return invoke


class ApprovalGate:
    def __init__(self, invoke, fix, reason, service="guarded-on-call-patient", wait_seconds=600,
                 poll_seconds=5, sleep=time.sleep, now=time.time, log=print):
        self.invoke = invoke
        self.fix = fix  # the proposed fix of the report: rollback, restart or none
        self.reason = reason
        self.service = service
        self.wait_seconds = wait_seconds
        self.poll_seconds = poll_seconds
        self.sleep = sleep
        self.now = now
        self.log = log
        self.used = False
        self.outcome = "not_asked"  # approved, denied, closed, timeout, error, not_allowed, already_used

    def _cancel(self, event, text, outcome):
        self.outcome = outcome
        event.cancel_tool = text

    def before_tool_call(self, event):
        tool_use = getattr(event, "tool_use", None)
        if not isinstance(tool_use, dict):
            return
        name = str(tool_use.get("name", "")).split("___")[-1]
        if name not in WRITE_NAMES:
            return  # a read tool: nothing to approve
        if WRITE_TOOLS.get(self.fix) != name:
            return self._cancel(event, NOT_ALLOWED, "not_allowed")
        if self.used:
            return self._cancel(event, NOT_ALLOWED, "already_used")
        inputs = tool_use.get("input")
        if not isinstance(inputs, dict):
            return self._cancel(event, NOT_ALLOWED, "not_allowed")
        approval_id = self._ask(name)
        if approval_id is None:
            return self._cancel(event, NOT_APPROVED, self.outcome)
        new_input = dict(inputs)
        new_input["approval_id"] = approval_id
        new_input["service"] = self.service
        event.tool_use = {**tool_use, "input": new_input}
        self.used = True

    def _ask(self, tool_name):
        try:
            reply = self.invoke({"op": "propose", "action": tool_name, "reason": clean(self.reason)})
        except Exception:  # noqa: BLE001
            self.outcome = "error"
            return None
        if not isinstance(reply, dict) or reply.get("ok") is not True or not ID_RE.fullmatch(str(reply.get("approval_id", ""))):
            self.outcome = "error"
            return None
        approval_id = reply["approval_id"]
        deadline = self.now() + self.wait_seconds
        expires = reply.get("expires_at")
        if isinstance(expires, int) and not isinstance(expires, bool):
            deadline = min(deadline, expires)
        self.log("approval requested for " + tool_name + " (id starts " + approval_id[:8] + "); waiting for the person")
        while True:
            try:
                answer = self.invoke({"op": "status", "approval_id": approval_id})
            except Exception:  # noqa: BLE001
                self.outcome = "error"
                return None
            value = answer.get("status") if isinstance(answer, dict) and answer.get("ok") is True else None
            if value == "approved":
                self.outcome = "approved"
                self.log("approved (id starts " + approval_id[:8] + ")")
                return approval_id
            if value != "pending":
                self.outcome = "denied" if value == "denied" else "closed"
                return None
            if self.now() >= deadline:
                self.outcome = "timeout"
                return None
            self.sleep(self.poll_seconds)


def attach(agent, gate, event_type=None):
    """Register the gate on an agent. The Strands event class is imported only here."""
    if event_type is None:
        from strands.hooks import BeforeToolCallEvent as event_type
    agent.hooks.add_callback(event_type, gate.before_tool_call)
