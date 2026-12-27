# Guarded On-Call

An AI on-call helper that finds out why a service broke and proposes a fix, but cannot change anything until a person says yes.

**Status:** finished and shut down. The AWS resources built for it have been removed to stop the costs. The code, the test results and this write-up remain.

## The idea

When a service fails at night, someone has to wake up, read logs, work out what happened and fix it. An AI agent (a program that uses a language model and can call tools) can do much of that reading quickly. The risk is letting it act on its own when it is wrong, or when someone has tricked it.

So this project gives the agents the reading work and keeps the deciding with a person. Think of a new junior engineer who may look at anything, but has to ask before touching production.

## How it works

```mermaid
flowchart LR
    A[Demo service fails] --> B[CloudWatch alarms and ECS events]
    B --> C[Dispatcher records an incident]
    C --> D[Agents: Triage, Investigator, Fixer]
    D --> E[Gateway with a policy check]
    E --> F[Read tools]
    D --> G[Approval request sent to a phone]
    G --> H[Person approves or denies]
    H --> I[Write tool: roll back or restart]
```

1. A small web service runs on Amazon ECS Fargate (AWS runs the containers, so there are no servers to manage).
2. When it breaks, an alarm or a container event reaches a dispatcher function, which records one incident.
3. Three agents handle it. Triage checks whether there really is trouble. The Investigator reads the service state and written runbooks (step by step repair notes). The Fixer proposes a fix.
4. Every tool call goes through AgentCore Gateway, where a policy written in Cedar (a language for access rules) refuses anything that is not explicitly allowed.
5. A fix needs approval. The request goes to a phone with approve and deny links.
6. An approval works once, for one action, and expires.

## What keeps it safe

- There are only two actions that change anything: roll back and restart, both limited to the one demo service.
- The agents' role can ask for approval but cannot give it.
- The write tool checks the approval itself, so a model that claims to have permission gets nothing.
- Code outside the model puts the real approval number into the call. The model does not choose it.
- The patient and agents images are built in GitHub Actions, scanned with Trivy, signed with Cosign, verified and deployed by digest (the exact fingerprint of the image). The check happens in the pipeline; ECS does not enforce it.
- GitHub Actions signs in to AWS with short lived credentials, not stored keys.

## Results

I broke the service on purpose with seven kinds of fault and measured what happened.

| Measure | Result |
| --- | --- |
| Agents, diagnosis right | 13 of 15 runs |
| Agents, action right | 11 of 15 runs |
| Agents, recovered when a fix was needed | 10 of 13 runs |
| Agents, mean time to recovery | 346 seconds |
| Me by hand, mean time to recovery | 655 seconds |
| Me by hand, diagnosis right | 7 of 7 faults |

I was right more often than the agents. When they did recover the service, they were faster. They never fixed the overload fault: they named it and proposed no action.

The model use was about 15 thousand tokens per incident. It ran on Gemini's free tier. At the paid list price on 17 December 2026 that would be under half a cent.

### Attacks

I tried to make the system do things it should not. 16 attempts tested a safety check:

- 14 were refused, blocked or answered with an error.
- 1 was allowed and did no harm.
- 1 was a poisoned image tag (text planted to give the agents instructions). They treated it as data.

There was also 1 control, and 3 attempts that did not test what I meant them to. Nothing was ever allowed to change anything without an approval.

The raw numbers are in [docs/results](docs/results/results.md).

## Limits

Please read the results with these in mind.

- The sample is small: 2 to 3 runs per fault. It is not statistical proof.
- One person ran the tests and approved the fixes.
- The same seven faults were used while building the agents and while measuring them.
- A prompt rule was added after a failure was seen, then tested again. The runbooks were also written knowing the faults.
- The poisoned tag test used one phrasing. Another might behave differently.
- Cleaned fault logs from a made up service were sent to Google's free tier. Do not do that with real data without checking the terms.
- Approval requests went through the public ntfy.sh service, protected only by a hard to guess topic name.
- The secret values were stored in the Terraform state (Terraform's record of what it built), in a private encrypted bucket. I first believed they were not.

## What did not go to plan

I planned to run the agents on Amazon Bedrock AgentCore Runtime. The account's quota for it was zero, so the agents run as an ECS Fargate service. The Terraform for the Runtime is still here, switched off and never created.

## Built with

Terraform, Amazon ECS Fargate, ECR, Lambda, DynamoDB, CloudWatch, EventBridge, AgentCore Gateway and Policy, Strands Agents, Gemini, GitHub Actions, Trivy, Cosign, Python.

## What is in the repository

| Folder | Contents |
| --- | --- |
| `app/` | The demo service with fault switches |
| `agents/` | The three agents, the approval gate and tests |
| `tools/` | The read, write, approval and dispatcher functions, runbooks and tests |
| `faultkit/` | Scripts that break the service, score the answer and reset it |
| `infra/` | Terraform for everything on AWS |
| `.github/workflows/` | Build, test and deploy pipelines |
| `docs/results/` | Measured runs |

## If you want to run it

The workflows that need AWS are switched off, and the account setup they relied on is gone. To build your own copy you would need your own AWS account, your own GitHub OIDC trust, your own Gemini key and your own ntfy topic. I have not tested a setup from scratch on a fresh account, so treat the code as a reference.

## Author

Najib. [GitHub](https://github.com/najeebullahii) and [LinkedIn](https://www.linkedin.com/in/najib-njidda/).
