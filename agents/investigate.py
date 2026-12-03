"""The investigator agent (Stage 7). It reads, it never acts.

An alarm has fired for the patient service. The agent takes the agent role, connects to the
gateway, keeps only the five read tools, investigates with a Gemini model and prints one JSON
document: the report and some facts about the run.

Usage:  python agents/investigate.py > /tmp/report.json
"""
import json
import os
import signal
import sys
import time

import boto3
from botocore.credentials import Credentials
from mcp_proxy_for_aws.client import aws_iam_streamablehttp_client
from strands import Agent
from strands.models.gemini import GeminiModel
from strands.tools.mcp.mcp_client import MCPClient

from report import get_report, read_tools_only, run_with_fallback
from investigator_prompt import SYSTEM_PROMPT

REGION = "us-east-1"
GATEWAY_NAME = "guarded-on-call-gateway"
AGENT_ROLE = "guarded-agent-role"
KEY_PARAMETER = "/guarded-on-call/gemini-api-key"
MODELS = tuple(os.environ["GEMINI_MODELS"].split(",")) if os.environ.get("GEMINI_MODELS") else ("gemini-3.1-flash-lite", "gemini-2.5-flash")
TIME_LIMIT = 150  # seconds for one attempt

# The prompt lives in investigator_prompt.py (plain text, tested in CI).

QUESTION = "An alarm fired for guarded-on-call-patient. Investigate and report."


class Deadline:
    """Stop a call that takes too long (works in the main thread on Linux)."""

    def __init__(self, seconds):
        self.seconds = seconds

    def _raise(self, signum, frame):
        raise TimeoutError(f"the attempt took longer than {self.seconds} seconds")

    def __enter__(self):
        signal.signal(signal.SIGALRM, self._raise)
        signal.alarm(self.seconds)

    def __exit__(self, *exc):
        signal.alarm(0)


def gateway_url():
    if os.environ.get("GATEWAY_URL"):
        return os.environ["GATEWAY_URL"]
    control = boto3.client("bedrock-agentcore-control", region_name=REGION)
    for item in control.list_gateways()["items"]:
        if item["name"] == GATEWAY_NAME:
            return control.get_gateway(gatewayIdentifier=item["gatewayId"])["gatewayUrl"]
    sys.exit(f"Gateway {GATEWAY_NAME} not found.")


def main():
    started = time.time()
    # The Gemini key is read with the caller's own credentials (the agent role cannot read it yet).
    key = boto3.client("ssm", region_name=REGION).get_parameter(Name=KEY_PARAMETER, WithDecryption=True)["Parameter"]["Value"]
    url = gateway_url()

    def safe(text):
        return str(text).replace(key, "***")

    # Take the agent role. From here on the gateway sees the agent identity.
    sts = boto3.client("sts", region_name=REGION)
    account = sts.get_caller_identity()["Account"]
    grant = sts.assume_role(RoleArn=f"arn:aws:iam::{account}:role/{AGENT_ROLE}", RoleSessionName="investigator")["Credentials"]
    creds = Credentials(grant["AccessKeyId"], grant["SecretAccessKey"], grant["SessionToken"])
    gateway = MCPClient(lambda: aws_iam_streamablehttp_client(endpoint=url, aws_region=REGION, aws_service="bedrock-agentcore", credentials=creds))

    try:
        with gateway:
            tools = read_tools_only(gateway.list_tools_sync())
            if len(tools) != 5:
                sys.exit(f"Expected 5 read tools from the gateway, found {len(tools)}.")
            tools_used, usage = [], {}

            def run_one(model_name):
                model = GeminiModel(client_args={"api_key": key}, model_id=model_name, params={"temperature": 0.2, "max_output_tokens": 1500})
                agent = Agent(model=model, tools=tools, system_prompt=SYSTEM_PROMPT, callback_handler=None)

                def ask(prompt):
                    with Deadline(TIME_LIMIT):
                        return str(agent(prompt))

                report = get_report(ask, QUESTION)
                tools_used[:] = list(agent.event_loop_metrics.tool_metrics.keys()) if hasattr(agent, "event_loop_metrics") else []
                try:
                    usage.update(agent.event_loop_metrics.accumulated_usage)
                except Exception:  # noqa: BLE001
                    pass
                return report

            model_used, report, notes = run_with_fallback(MODELS, run_one)
    except SystemExit:
        raise
    except Exception as err:  # noqa: BLE001
        sys.exit("Failed: " + type(err).__name__ + ": " + safe(err)[:500])

    meta = {
        "model": model_used,
        "seconds": round(time.time() - started),
        "tools_used": tools_used,
        "input_tokens": usage.get("inputTokens"),
        "output_tokens": usage.get("outputTokens"),
        "failed_before": notes,
    }
    print(json.dumps({"report": report, "meta": meta}, indent=2))


if __name__ == "__main__":
    main()
