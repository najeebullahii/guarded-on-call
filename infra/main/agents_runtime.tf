# The hosted agents on AgentCore Runtime (Stage 9, part 3). The runtime starts the signed image that the agents
# workflow pushed when pull request 27 was merged. It runs as the narrow runtime role from agents_platform.tf,
# in the PUBLIC network mode (it must reach the Gemini web API), and finds the gateway through one setting.
# Later image changes are made by the workflow (it will update the runtime to the digest it has just signed and
# verified), so Terraform ignores the image after the runtime exists.

locals {
  agents_initial_image = "${aws_ecr_repository.agents.repository_url}@sha256:986dbe644192a4eab252902bf682b19b3624fd2fb9b72bf3379d3fe75e41981a"
}

resource "aws_bedrockagentcore_agent_runtime" "agents" {
  agent_runtime_name = local.agents_runtime_name
  description        = "Guarded On-Call hosted agents: triage, investigator and fixer"
  role_arn           = aws_iam_role.runtime.arn

  agent_runtime_artifact {
    container_configuration {
      container_uri = local.agents_initial_image
    }
  }

  network_configuration {
    network_mode = "PUBLIC"
  }

  environment_variables = {
    GATEWAY_URL = aws_bedrockagentcore_gateway.main.gateway_url
  }

  lifecycle {
    ignore_changes = [agent_runtime_artifact]
  }

  depends_on = [aws_iam_role_policy.runtime]
}

output "agents_runtime_arn" {
  value = aws_bedrockagentcore_agent_runtime.agents.agent_runtime_arn
}

output "agents_runtime_id" {
  value = aws_bedrockagentcore_agent_runtime.agents.agent_runtime_id
}
