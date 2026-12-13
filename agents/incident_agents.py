"""The three steps of the pipeline as Strands agents (Stage 8, part D2b).

The module imports no third party package: the agent factory, the deadline and the Strands event class are passed in
(the runner passes the real ones), so the wiring is tested with fakes. What it guarantees:
- the triage agent holds ONE read tool, the investigator the five read tools, and the fixer only the ONE write tool
  that matches the proposed fix;
- the fixer's write calls go through the approval gate, which is attached to the fixer agent only;
- the investigator's report is validated by `parse_report` before anything else sees it."""
import contextlib
import json
import sys
import time

from approval_gate import ApprovalGate, attach, clean
from pipeline import FIXER_PROMPT, TOOL_FOR_FIX, TRIAGE_PROMPT, Steps, fixer_text
from report import get_report, read_tools_only, run_with_fallback

TIME_LIMIT = 150  # seconds for one model attempt
READ_TOOLS = 5
# Step limits for ONE agent: (model calls, tool calls). The investigator's prompt allows 8 tool calls, so this is a
# backstop. The fixer has no tool limit here: its one write call is controlled by the approval gate.
LIMITS = {"triage": (4, 3), "investigator": (12, 12), "fixer": (4, None)}
TOOL_LIMIT_TEXT = "The step limit is reached. Do not call any more tools. Answer now with what you already have."


class StepLimitError(RuntimeError):
    """An agent asked the model too many times."""


def to_stderr(text):
    print(text, file=sys.stderr, flush=True)


class StepLimit:
    """Counts the model calls and tool calls of one agent. Extra tool calls are cancelled; extra model calls end the run."""

    def __init__(self, role, max_model_calls, max_tool_calls=None, log=to_stderr):
        self.role = role
        self.max_model_calls = max_model_calls
        self.max_tool_calls = max_tool_calls
        self.log = log
        self.model_calls = 0
        self.tool_calls = 0
        self.hits = 0

    def before_model_call(self, event):
        if self.model_calls >= self.max_model_calls:
            self.hits += 1
            self.log("step limit: %s reached %d model calls, stopping" % (self.role, self.max_model_calls))
            raise StepLimitError(self.role + " reached its model call limit")
        self.model_calls += 1

    def before_tool_call(self, event):
        if self.max_tool_calls is None:
            return
        if self.tool_calls >= self.max_tool_calls:
            self.hits += 1
            self.log("step limit: %s reached %d tool calls, cancelling" % (self.role, self.max_tool_calls))
            event.cancel_tool = TOOL_LIMIT_TEXT
            return
        self.tool_calls += 1


def role_of(prompt):
    return "triage" if prompt == TRIAGE_PROMPT else "fixer" if prompt == FIXER_PROMPT else "investigator"


def attach_limit(agent, limit, events=None):
    """Register the limit on an agent. The Strands event classes are imported only here."""
    if events is None:
        from strands.hooks import BeforeModelCallEvent, BeforeToolCallEvent

        events = (BeforeModelCallEvent, BeforeToolCallEvent)
    agent.hooks.add_callback(events[0], limit.before_model_call)
    agent.hooks.add_callback(events[1], limit.before_tool_call)


def from_step_limit(err):
    """Strands wraps an error raised in a hook, so the cause is checked too."""
    return isinstance(err, StepLimitError) or isinstance(err.__cause__, StepLimitError)


def short_name(tool):
    return str(tool.tool_name).split("___")[-1]


def no_deadline(seconds):
    return contextlib.nullcontext()


METRIC_NAMESPACE = "GuardedOnCall"
METRICS = (("Incidents", "Count"), ("Errors", "Count"), ("Seconds", "Seconds"), ("InputTokens", "Count"),
           ("OutputTokens", "Count"), ("ModelCalls", "Count"), ("ToolCalls", "Count"), ("LimitHits", "Count"))


def usage_summary(record):
    """Add up what the agents of one incident used. `record` holds (limit, agent) pairs."""
    total = {"InputTokens": 0, "OutputTokens": 0, "ModelCalls": 0, "ToolCalls": 0, "LimitHits": 0, "tools": {}}
    for limit, agent in record:
        total["ModelCalls"] += limit.model_calls
        total["LimitHits"] += limit.hits
        metrics = getattr(agent, "event_loop_metrics", None)
        if metrics is None:
            continue
        usage = getattr(metrics, "accumulated_usage", None) or {}
        total["InputTokens"] += usage.get("inputTokens", 0)
        total["OutputTokens"] += usage.get("outputTokens", 0)
        for name, item in (getattr(metrics, "tool_metrics", None) or {}).items():
            short = str(name).split("___")[-1]
            total["tools"][short] = total["tools"].get(short, 0) + item.call_count
            total["ToolCalls"] += item.call_count
    return total


def metrics_line(result, usage, seconds, now):
    """One log line in the CloudWatch embedded metric format: CloudWatch turns it into metrics by itself."""
    outcome = str((result or {}).get("outcome", "crashed"))
    body = {name: usage.get(name, 0) for name, _unit in METRICS}
    body.update({"Incidents": 1, "Errors": 1 if outcome in ("error", "crashed") else 0, "Seconds": round(seconds)})
    body.update({"Service": "agents", "outcome": outcome, "tools": usage.get("tools", {})})
    body["_aws"] = {"Timestamp": int(now * 1000), "CloudWatchMetrics": [{
        "Namespace": METRIC_NAMESPACE, "Dimensions": [["Service"]],
        "Metrics": [{"Name": name, "Unit": unit} for name, unit in METRICS]}]}
    return json.dumps(body)


def make_new_agent(key, log=to_stderr, record=None):
    """The real agent factory: a Gemini model and a Strands agent. Strands is imported only here."""

    def new_agent(model_name, tools, prompt):
        from strands import Agent
        from strands.models.gemini import GeminiModel

        model = GeminiModel(client_args={"api_key": key}, model_id=model_name, params={"temperature": 0.2, "max_output_tokens": 1500})
        agent = Agent(model=model, tools=tools, system_prompt=prompt, callback_handler=None)
        role = role_of(prompt)
        limit = StepLimit(role, *LIMITS[role], log=log)
        attach_limit(agent, limit)
        if record is not None:
            record.append((limit, agent))
        return agent

    return new_agent


def make_asker(model_names, new_agent, tools, prompt, deadline, seconds, sleep):
    """A function text -> answer text. One agent for each model is kept, so a repair question keeps its context.
    A busy or timeout error moves on to the next model."""
    agents = {}

    def ask(text):
        def run_one(name):
            if name not in agents:
                agents[name] = new_agent(name, tools, prompt)
            with deadline(seconds):
                return str(agents[name](text))

        return run_with_fallback(model_names, run_one, sleep=sleep)[1]

    return ask


def build_steps(tools, model_names, new_agent, investigator_prompt, gate_invoke, deadline=no_deadline, wait_seconds=600,
                time_limit=TIME_LIMIT, sleep=time.sleep, log=print, event_type=None):
    read_tools = read_tools_only(tools)
    if len(read_tools) != READ_TOOLS:
        raise RuntimeError("expected %d read tools from the gateway, found %d" % (READ_TOOLS, len(read_tools)))
    triage_tools = [tool for tool in read_tools if short_name(tool) == "get_service_state"]
    if len(triage_tools) != 1:
        raise RuntimeError("the gateway does not offer get_service_state exactly once")

    triage_ask = make_asker(model_names, new_agent, triage_tools, TRIAGE_PROMPT, deadline, time_limit, sleep)
    investigate_ask = make_asker(model_names, new_agent, read_tools, investigator_prompt, deadline, time_limit, sleep)

    def investigate(text):
        return get_report(investigate_ask, text)

    def fix(report):
        tool_name = TOOL_FOR_FIX[report["proposed_fix"]]
        fixer_tools = [tool for tool in tools if short_name(tool) == tool_name and not tool.tool_name.startswith("readtools___")]
        if len(fixer_tools) != 1:
            raise RuntimeError("the gateway does not offer exactly one tool named " + tool_name)
        gate = ApprovalGate(gate_invoke, report["proposed_fix"], report["summary"], wait_seconds=wait_seconds, log=log)
        agent = new_agent(model_names[0], fixer_tools, FIXER_PROMPT)  # one model, no fallback: a retry would ask the person twice
        attach(agent, gate, event_type=event_type)
        with deadline(time_limit + wait_seconds + 30):
            try:
                answer = str(agent(fixer_text(report)))
            except Exception as err:  # noqa: BLE001
                # The limit stops only before a model call, so an approved action has already run: report it.
                if not (gate.used and from_step_limit(err)):
                    raise
                answer = "stopped by the step limit after the action"
        # The truth is what the gate did, never what the model says it did.
        return {"acted": gate.used, "outcome": gate.outcome, "answer": clean(answer, 200)}

    return Steps(triage_ask, investigate, fix)
