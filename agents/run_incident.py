"""The incident runner (Stage 8, part D2b). It runs the pipeline (triage, investigator, fixer) for the incidents that the
dispatcher records, or for one made up event.

It takes the agent role, connects to the gateway and builds the three agents. The fixer's write calls go through the
approval gate, which asks the person's phone and writes the approval id itself. The incident table is used with the
caller's own credentials; the agent role can only read, invoke the approval function and call the gateway.

Usage:
  python agents/run_incident.py --watch [--rounds N] [--wait SECONDS] > /tmp/incident.json
  python agents/run_incident.py --simulate "text of an event" [--wait SECONDS]
The result of each incident is printed as one JSON document; progress goes to the error output."""
import argparse
import json
import sys
import time

import boto3
from botocore.credentials import Credentials
from mcp_proxy_for_aws.client import aws_iam_streamablehttp_client
from strands.tools.mcp.mcp_client import MCPClient

import approval_gate
import incident_agents
import incident_store
import investigate
import pipeline

REGION = "us-east-1"
TABLE = "guarded-on-call-incidents"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--watch", action="store_true", help="poll the incident table")
    parser.add_argument("--rounds", type=int, default=None, help="stop after this many polls")
    parser.add_argument("--simulate", metavar="TEXT", help="run the pipeline once for a made up event")
    parser.add_argument("--wait", type=int, default=600, help="seconds to wait for the person's decision")
    args = parser.parse_args()
    if bool(args.watch) == bool(args.simulate):
        sys.exit("Use exactly one of --watch or --simulate.")

    key = boto3.client("ssm", region_name=REGION).get_parameter(Name=investigate.KEY_PARAMETER, WithDecryption=True)["Parameter"]["Value"]
    url = investigate.gateway_url()

    def safe(text):
        return str(text).replace(key, "***")

    def note(text):
        print(safe(text), file=sys.stderr, flush=True)

    sts = boto3.client("sts", region_name=REGION)
    account = sts.get_caller_identity()["Account"]
    grant = sts.assume_role(RoleArn=f"arn:aws:iam::{account}:role/{investigate.AGENT_ROLE}", RoleSessionName="incident-runner")["Credentials"]
    creds = Credentials(grant["AccessKeyId"], grant["SecretAccessKey"], grant["SessionToken"])
    gateway = MCPClient(lambda: aws_iam_streamablehttp_client(endpoint=url, aws_region=REGION, aws_service="bedrock-agentcore", credentials=creds))
    lambda_client = boto3.client("lambda", region_name=REGION, aws_access_key_id=grant["AccessKeyId"],
                                 aws_secret_access_key=grant["SecretAccessKey"], aws_session_token=grant["SessionToken"])
    invoke = approval_gate.lambda_invoker(lambda_client)

    try:
        with gateway:
            steps = incident_agents.build_steps(
                gateway.list_tools_sync(), investigate.MODELS, incident_agents.make_new_agent(key), investigate.SYSTEM_PROMPT,
                invoke, deadline=investigate.Deadline, wait_seconds=args.wait, log=note,
            )

            def handle(incident):
                result = pipeline.run_pipeline(incident, steps, log=note)
                print(json.dumps(result, indent=2), flush=True)
                return result

            if args.simulate:
                incident = {"signal": "manual:simulate", "event_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "reason": args.simulate}
                handle(incident)
            else:
                note("watching the incident table (stop with Ctrl+C)")
                incident_store.watch(boto3.client("dynamodb", region_name=REGION), TABLE, handle, poll_seconds=10, rounds=args.rounds, log=note)
    except (SystemExit, KeyboardInterrupt):
        raise
    except Exception as err:  # noqa: BLE001
        sys.exit("Failed: " + type(err).__name__ + ": " + safe(err)[:500])


if __name__ == "__main__":
    main()
