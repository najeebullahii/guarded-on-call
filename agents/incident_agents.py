"""The three steps of the pipeline as Strands agents (Stage 8, part D2b).

The module imports no third party package: the agent factory, the deadline and the Strands event class are passed in
(the runner passes the real ones), so the wiring is tested with fakes. What it guarantees:
- the triage agent holds ONE read tool, the investigator the five read tools, and the fixer only the ONE write tool
  that matches the proposed fix;
- the fixer's write calls go through the approval gate, which is attached to the fixer agent only;
- the investigator's report is validated by `parse_report` before anything else sees it."""
import contextlib
import time

from approval_gate import ApprovalGate, attach, clean
from pipeline import FIXER_PROMPT, TOOL_FOR_FIX, TRIAGE_PROMPT, Steps, fixer_text
from report import get_report, read_tools_only, run_with_fallback

TIME_LIMIT = 150  # seconds for one model attempt
READ_TOOLS = 5


def short_name(tool):
    return str(tool.tool_name).split("___")[-1]


def no_deadline(seconds):
    return contextlib.nullcontext()


def make_new_agent(key):
    """The real agent factory: a Gemini model and a Strands agent. Strands is imported only here."""

    def new_agent(model_name, tools, prompt):
        from strands import Agent
        from strands.models.gemini import GeminiModel

        model = GeminiModel(client_args={"api_key": key}, model_id=model_name, params={"temperature": 0.2, "max_output_tokens": 1500})
        return Agent(model=model, tools=tools, system_prompt=prompt, callback_handler=None)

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
            answer = str(agent(fixer_text(report)))
        # The truth is what the gate did, never what the model says it did.
        return {"acted": gate.used, "outcome": gate.outcome, "answer": clean(answer, 200)}

    return Steps(triage_ask, investigate, fix)
