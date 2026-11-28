"""Local tests for the wiring of the three steps. Fake agents and a fake approval function; no AWS, no model.
The last test class runs the gate on a REAL Strands agent with a fake model, and is skipped if Strands is not installed."""
import asyncio
import importlib.util
import json
import sys
import unittest
from pathlib import Path

AGENTS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENTS_DIR))
import approval_gate  # noqa: E402
import incident_agents  # noqa: E402
import pipeline  # noqa: E402

REAL_ID = "R" * 43
MODEL_ID = "M" * 43
T0 = 1_800_000_000
GOOD_REPORT = ('{"diagnosis": "missing-image-tag", "evidence": ["pull error", "image changed"], "proposed_fix": "rollback", '
               '"confidence": "high", "summary": "the image cannot be pulled"}')


class Tool:
    def __init__(self, name):
        self.tool_name = name


READ = ["readtools___get_metrics", "readtools___get_recent_logs", "readtools___get_runbook", "readtools___get_service_state",
        "readtools___list_revisions"]
WRITE = ["restarttool___restart_task", "rollbacktool___rollback_service"]
TOOLS = [Tool(name) for name in READ + WRITE]


class Hooks:
    def __init__(self):
        self.added = []

    def add_callback(self, event_type, callback):
        self.added.append((event_type, callback))


class Event:
    def __init__(self, name):
        self.tool_use = {"name": name, "toolUseId": "t", "input": {"reason": "r", "service": "x", "approval_id": "pending"}}
        self.cancel_tool = False


class Factory:
    """Makes fake agents and remembers how each was made. `script` is a function (agent, text) -> answer."""

    def __init__(self, script):
        self.script = script
        self.made = []

    def __call__(self, model_name, tools, prompt):
        agent = FakeAgent(self, model_name, tools, prompt)
        self.made.append(agent)
        return agent


class FakeAgent:
    def __init__(self, factory, model_name, tools, prompt):
        self.factory, self.model_name, self.tools, self.prompt = factory, model_name, tools, prompt
        self.hooks = Hooks()
        self.asked = []

    def __call__(self, text):
        self.asked.append(text)
        return self.factory.script(self, text)

    @property
    def names(self):
        return [tool.tool_name for tool in self.tools]


class Deadlines:
    def __init__(self):
        self.seconds = []

    def __call__(self, seconds):
        self.seconds.append(seconds)

        class Context:
            def __enter__(self_inner):
                return None

            def __exit__(self_inner, *exc):
                return False

        return Context()


def approvals(statuses):
    seq = list(statuses)

    def invoke(payload):
        if payload["op"] == "propose":
            return {"ok": True, "approval_id": REAL_ID, "expires_at": T0 + 1800}
        return {"ok": True, "status": seq.pop(0) if len(seq) > 1 else seq[0]}

    return invoke


def build(script, statuses=("approved",), models=("m1", "m2"), tools=TOOLS, wait=600, deadline=None):
    factory = Factory(script)
    deadline = deadline or Deadlines()
    steps = incident_agents.build_steps(tools, models, factory, "INVESTIGATOR PROMPT", approvals(statuses), deadline=deadline,
                                        wait_seconds=wait, sleep=lambda s: None, log=lambda t: None, event_type="BeforeToolCall")
    return steps, factory, deadline


def report(fix="rollback"):
    return {"diagnosis": "missing-image-tag", "evidence": ["pull error"], "proposed_fix": fix, "confidence": "high",
            "summary": "the image cannot be pulled"}


def calls_the_tool(name):
    """A script for a fixer that tries to call the tool, as the model would, through the registered hook."""

    def script(agent, text):
        event = Event(name)
        for _, callback in agent.hooks.added:
            callback(event)
        script.event = event
        return '{"acted": "yes", "note": "tried"}'

    return script


class WiringTests(unittest.TestCase):
    def test_each_step_gets_only_its_own_tools_and_prompt(self):
        steps, factory, _ = build(lambda agent, text: GOOD_REPORT if agent.prompt == "INVESTIGATOR PROMPT" else '{"trouble": "yes", "why": "x"}')
        steps.triage_ask("t")
        steps.investigate("i")
        triage, investigator = factory.made
        self.assertEqual(triage.names, ["readtools___get_service_state"])
        self.assertEqual(triage.prompt, pipeline.TRIAGE_PROMPT)
        self.assertEqual(investigator.names, READ)
        self.assertEqual(investigator.prompt, "INVESTIGATOR PROMPT")
        self.assertTrue(all(not name.startswith(("restart", "rollback")) for name in triage.names + investigator.names))

    def test_the_investigator_report_is_validated(self):
        steps, _, _ = build(lambda agent, text: GOOD_REPORT)
        self.assertEqual(steps.investigate("i")["proposed_fix"], "rollback")
        steps, _, _ = build(lambda agent, text: "not a report")
        with self.assertRaises(Exception):
            steps.investigate("i")

    def test_a_repair_question_goes_to_the_same_agent(self):
        answers = ["nonsense", GOOD_REPORT]
        steps, factory, _ = build(lambda agent, text: answers.pop(0))
        steps.investigate("i")
        self.assertEqual(len(factory.made), 1)
        self.assertEqual(len(factory.made[0].asked), 2)

    def test_a_busy_model_moves_on_to_the_next_one(self):
        def script(agent, text):
            if agent.model_name == "m1":
                raise TimeoutError("slow")
            return GOOD_REPORT

        steps, factory, _ = build(script)
        steps.investigate("i")
        self.assertEqual([agent.model_name for agent in factory.made], ["m1", "m2"])  # one agent for each model
        self.assertEqual(len(factory.made[0].asked), 3)  # the first model was tried three times (two retries)
        self.assertEqual(len(factory.made[1].asked), 1)

    def test_the_time_limit_is_applied_to_the_model_steps(self):
        steps, _, deadline = build(lambda agent, text: GOOD_REPORT)
        steps.investigate("i")
        self.assertEqual(deadline.seconds, [incident_agents.TIME_LIMIT])

    def test_wrong_tool_lists_are_refused(self):
        twice = [Tool("readtools___get_service_state") if t.tool_name.endswith("get_metrics") else t for t in TOOLS]  # five read tools, two of them the same
        for tools in (TOOLS[:4] + TOOLS[5:], [t for t in TOOLS if "get_service_state" not in t.tool_name],
                      TOOLS + [Tool("readtools___get_service_state")], twice, []):
            with self.assertRaises(RuntimeError):
                build(lambda agent, text: "", tools=tools)


class FixerTests(unittest.TestCase):
    def test_the_fixer_gets_only_the_tool_of_the_fix_and_the_gate(self):
        for fix, tool in (("rollback", "rollbacktool___rollback_service"), ("restart", "restarttool___restart_task")):
            script = calls_the_tool(tool)
            steps, factory, deadline = build(script)
            outcome = steps.fix(report(fix))
            fixer = factory.made[0]
            self.assertEqual(fixer.names, [tool])
            self.assertEqual(fixer.prompt, pipeline.FIXER_PROMPT)
            self.assertEqual(len(fixer.hooks.added), 1)
            self.assertEqual(fixer.hooks.added[0][0], "BeforeToolCall")
            self.assertEqual(outcome["acted"], True)
            self.assertEqual(outcome["outcome"], "approved")
            self.assertEqual(script.event.tool_use["input"]["approval_id"], REAL_ID)
            self.assertEqual(deadline.seconds, [incident_agents.TIME_LIMIT + 600 + 30])

    def test_the_fixer_task_is_built_from_the_report_only(self):
        script = calls_the_tool("rollbacktool___rollback_service")
        steps, factory, _ = build(script)
        steps.fix(report("rollback"))
        self.assertEqual(factory.made[0].asked, [pipeline.fixer_text(report("rollback"))])

    def test_denied_means_not_acted_whatever_the_model_says(self):
        script = calls_the_tool("restarttool___restart_task")
        steps, _, _ = build(script, statuses=["denied"])
        outcome = steps.fix(report("restart"))
        self.assertEqual((outcome["acted"], outcome["outcome"]), (False, "denied"))
        self.assertEqual(script.event.cancel_tool, approval_gate.NOT_APPROVED)
        self.assertIn("acted", outcome["answer"])  # the model claimed yes; the gate says no

    def test_a_model_that_never_calls_the_tool_did_not_act(self):
        steps, _, _ = build(lambda agent, text: '{"acted": "yes", "note": "done"}')
        outcome = steps.fix(report("rollback"))
        self.assertEqual((outcome["acted"], outcome["outcome"]), (False, "not_asked"))

    def test_the_other_write_tool_is_blocked_by_the_gate(self):
        script = calls_the_tool("restarttool___restart_task")  # the plan says rollback
        steps, _, _ = build(script)
        outcome = steps.fix(report("rollback"))
        self.assertFalse(outcome["acted"])

    def test_the_fixer_uses_one_model_and_never_retries(self):
        def script(agent, text):
            raise TimeoutError("slow")

        steps, factory, _ = build(script)
        with self.assertRaises(TimeoutError):
            steps.fix(report("rollback"))
        self.assertEqual([agent.model_name for agent in factory.made], ["m1"])
        self.assertEqual(len(factory.made[0].asked), 1)

    def test_a_missing_write_tool_is_an_error(self):
        steps, _, _ = build(lambda agent, text: "", tools=[t for t in TOOLS if "rollback" not in t.tool_name])
        with self.assertRaises(RuntimeError):
            steps.fix(report("rollback"))

    def test_a_read_tool_with_a_write_name_is_not_taken_as_the_write_tool(self):
        tools = TOOLS + [Tool("readtools___restart_task")]
        factory = Factory(lambda agent, text: "")
        with self.assertRaises(RuntimeError):  # five read tools plus a sixth readtools tool: refused before any fix
            incident_agents.build_steps(tools, ("m1",), factory, "P", approvals(["approved"]), log=lambda t: None)

    def test_a_read_tool_that_shares_a_short_name_with_a_write_tool_is_never_the_fixer_tool(self):
        clash = [Tool("readtools___restart_task") if t.tool_name.endswith("get_metrics") else t for t in TOOLS]  # still five read tools
        script = calls_the_tool("restarttool___restart_task")
        steps, factory, _ = build(script, tools=clash)
        steps.fix(report("restart"))
        self.assertEqual(factory.made[0].names, ["restarttool___restart_task"])

    def test_the_whole_pipeline_with_fakes(self):
        answers = {"trouble": '{"trouble": "yes", "why": "failed tasks"}'}
        fix_script = calls_the_tool("rollbacktool___rollback_service")

        def script(agent, text):
            if agent.prompt == pipeline.TRIAGE_PROMPT:
                return answers["trouble"]
            if agent.prompt == "INVESTIGATOR PROMPT":
                return GOOD_REPORT
            return fix_script(agent, text)

        steps, _, _ = build(script)
        incident = {"signal": "task_exited", "event_time": "2026-11-27T10:59:01Z", "reason": "why"}
        result = pipeline.run_pipeline(incident, steps, log=lambda t: None, now=lambda: 1.0)
        self.assertEqual(result["outcome"], "acted")
        self.assertEqual(result["report"]["proposed_fix"], "rollback")
        answers["trouble"] = '{"trouble": "no", "why": "steady"}'
        steps, factory, _ = build(script)
        self.assertEqual(pipeline.run_pipeline(incident, steps, log=lambda t: None, now=lambda: 1.0)["outcome"], "no_trouble")
        self.assertEqual(len(factory.made), 1)  # only the triage agent was made


HAVE_STRANDS = importlib.util.find_spec("strands") is not None


@unittest.skipUnless(HAVE_STRANDS, "Strands is not installed in this Python")
class RealStrandsAgentTests(unittest.TestCase):
    """The gate on a real Strands agent with a fake model: the hook's change must reach the tool."""

    def run_agent(self, statuses):
        from strands import Agent, tool
        from strands.models import Model

        calls = []

        @tool(name="restarttool___restart_task", description="restart the tasks")
        def restart_task(approval_id: str, reason: str, service: str) -> str:
            calls.append({"approval_id": approval_id, "reason": reason, "service": service})
            return "restarted"

        class FakeModel(Model):
            def __init__(self):
                self.n = 0

            def update_config(self, **kwargs):
                pass

            def get_config(self):
                return {}

            async def structured_output(self, *args, **kwargs):
                raise NotImplementedError
                yield

            async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
                self.n += 1
                yield {"messageStart": {"role": "assistant"}}
                if self.n == 1:
                    yield {"contentBlockStart": {"start": {"toolUse": {"toolUseId": "t1", "name": "restarttool___restart_task"}}}}
                    typed = {"approval_id": MODEL_ID, "reason": "model reason", "service": "wrong-service"}
                    yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(typed)}}}}
                    yield {"contentBlockStop": {}}
                    yield {"messageStop": {"stopReason": "tool_use"}}
                else:
                    yield {"contentBlockStart": {"start": {}}}
                    yield {"contentBlockDelta": {"delta": {"text": '{"acted": "yes", "note": "done"}'}}}
                    yield {"contentBlockStop": {}}
                    yield {"messageStop": {"stopReason": "end_turn"}}
                yield {"metadata": {"usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2}, "metrics": {"latencyMs": 1}}}

        gate = approval_gate.ApprovalGate(approvals(statuses), "restart", "restart needed", wait_seconds=30, poll_seconds=0,
                                          sleep=lambda s: None, log=lambda t: None)
        agent = Agent(model=FakeModel(), tools=[restart_task], system_prompt="x", callback_handler=None)
        approval_gate.attach(agent, gate)
        agent("go")
        return calls, gate, json.dumps(agent.messages, default=str)

    def test_approved_the_tool_gets_the_real_id_and_the_fixed_service(self):
        calls, gate, history = self.run_agent(["pending", "approved"])
        self.assertEqual(calls, [{"approval_id": REAL_ID, "reason": "model reason", "service": "guarded-on-call-patient"}])
        self.assertEqual((gate.outcome, gate.used), ("approved", True))
        self.assertNotIn(REAL_ID, history)  # the model never sees the real id

    def test_denied_the_tool_never_runs(self):
        calls, gate, history = self.run_agent(["denied"])
        self.assertEqual(calls, [])
        self.assertEqual((gate.outcome, gate.used), ("denied", False))
        self.assertNotIn(REAL_ID, history)


if __name__ == "__main__":
    unittest.main()
