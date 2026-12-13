"""Tests for the usage record and the metric line of the hosted agents. Standard library only."""
import json
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import incident_agents as agents  # noqa: E402


def pair(model_calls, hits, tokens_in, tokens_out, tools):
    metrics = types.SimpleNamespace(accumulated_usage={"inputTokens": tokens_in, "outputTokens": tokens_out},
                                    tool_metrics={name: types.SimpleNamespace(call_count=n) for name, n in tools.items()})
    return types.SimpleNamespace(model_calls=model_calls, hits=hits), types.SimpleNamespace(event_loop_metrics=metrics)


class UsageTests(unittest.TestCase):
    def test_the_agents_of_one_incident_are_added_up(self):
        record = [pair(2, 0, 100, 10, {"a___read": 1}), pair(3, 1, 200, 20, {"b___read": 2, "w___fix": 1})]
        self.assertEqual(agents.usage_summary(record), {"InputTokens": 300, "OutputTokens": 30, "ModelCalls": 5,
                                                        "ToolCalls": 4, "LimitHits": 1, "tools": {"read": 3, "fix": 1}})

    def test_an_agent_without_measurements_counts_only_its_calls(self):
        usage = agents.usage_summary([(types.SimpleNamespace(model_calls=1, hits=0), object())])
        self.assertEqual((usage["ModelCalls"], usage["InputTokens"], usage["ToolCalls"]), (1, 0, 0))

    def test_both_limits_count_a_hit(self):
        limit = agents.StepLimit("triage", 0, 0, log=lambda text: None)
        limit.before_tool_call(types.SimpleNamespace(cancel_tool=False))
        with self.assertRaises(agents.StepLimitError):
            limit.before_model_call(None)
        self.assertEqual(limit.hits, 2)

    def test_the_line_is_in_the_embedded_metric_format(self):
        line = json.loads(agents.metrics_line({"outcome": "acted"}, agents.usage_summary([pair(2, 0, 5, 6, {})]), 93.6, 1700.5))
        directive = line["_aws"]["CloudWatchMetrics"][0]
        self.assertEqual(line["_aws"]["Timestamp"], 1700500)
        self.assertEqual((directive["Namespace"], directive["Dimensions"]), ("GuardedOnCall", [["Service"]]))
        for metric in directive["Metrics"]:
            self.assertIsInstance(line[metric["Name"]], int, metric["Name"])
        self.assertEqual((line["Service"], line["Seconds"], line["Errors"], line["InputTokens"]), ("agents", 94, 0, 5))

    def test_a_failed_or_crashed_incident_counts_as_an_error(self):
        for result in ({"outcome": "error"}, None):
            with self.subTest(result=result):
                line = json.loads(agents.metrics_line(result, agents.usage_summary([]), 1, 2))
                self.assertEqual((line["Incidents"], line["Errors"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
