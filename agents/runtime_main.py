"""The hosted agents (Stage 9). AgentCore Runtime starts this file in the container.

It serves GET /ping and POST /invocations (runtime_app.py) in a second thread. In the main thread it waits for wake ups.
For each wake up it does what the laptop runner does: read the incident item, claim it with one conditional update, run
the pipeline (triage, investigator, fixer behind the approval gate) and close the item. Nothing from the wake up call
reaches the pipeline. Everything runs as the runtime role: the gateway, the approval function, the Gemini key and the
incident item. The settings come from the environment (runtime_config.py).

With HOST_MODE=poll (ECS Fargate) there is no web server and no wake up: it reads the incident item every POLL_SECONDS
seconds and everything else is the same, under the task role."""
import json
import os
import signal
import sys
import threading
import time

import boto3
from mcp_proxy_for_aws.client import aws_iam_streamablehttp_client
from strands.tools.mcp.mcp_client import MCPClient

import approval_gate
import incident_agents
import incident_store
import investigate
import investigator_prompt
import pipeline
import runtime_app
import runtime_config

REGION = "us-east-1"
TABLE = "guarded-on-call-incidents"


def main():
    try:
        config = runtime_config.load_config(os.environ)
        host = runtime_config.load_host_settings(os.environ)
    except runtime_config.ConfigError as err:
        sys.exit("Configuration error: " + str(err))

    redact = runtime_config.Redactor()

    def note(text):
        print(redact(text), file=sys.stderr, flush=True)

    def handle(incident):
        record, result, started = [], None, time.time()
        try:
            note("prompt version " + investigator_prompt.PROMPT_VERSION)
            key = boto3.client("ssm", region_name=REGION).get_parameter(Name=investigate.KEY_PARAMETER, WithDecryption=True)["Parameter"]["Value"]
            redact.add(key)
            gateway = MCPClient(lambda: aws_iam_streamablehttp_client(endpoint=config["gateway_url"], aws_region=REGION, aws_service="bedrock-agentcore"))
            invoke = approval_gate.lambda_invoker(boto3.client("lambda", region_name=REGION))
            with gateway:
                steps = incident_agents.build_steps(
                    gateway.list_tools_sync(), investigate.MODELS, incident_agents.make_new_agent(key, log=note, record=record), investigator_prompt.SYSTEM_PROMPT,
                    invoke, deadline=investigate.Deadline, wait_seconds=config["approval_wait_seconds"], log=note,
                )
                result = pipeline.run_pipeline(incident, steps, log=note)
            print(redact(json.dumps(result)), flush=True)
            return result
        except Exception as err:  # noqa: BLE001
            note("the incident failed: " + type(err).__name__ + ": " + str(err)[:300])
            raise
        finally:
            usage = incident_agents.usage_summary(record)
            print(incident_agents.metrics_line(result, usage, time.time() - started, time.time()), flush=True)

    dynamodb = boto3.client("dynamodb", region_name=REGION)

    def work():
        return incident_store.work_once(dynamodb, TABLE, handle)

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda signum, frame: stop.set())
    if host["mode"] == "poll":
        note("the hosted agents are running; checking the incident table every %d seconds" % host["poll_seconds"])
        runtime_app.run_poller(work, stop, host["poll_seconds"], log=note)
        note("the hosted agents are stopping")
        return
    state = runtime_app.State()
    server = runtime_app.start_server(state, log=note)
    note("the hosted agents are running; waiting for wake ups")
    try:
        runtime_app.run_worker(state, work, stop, log=note)
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
