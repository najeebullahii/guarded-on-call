# The rulebook for the gateway (Stage 6, part one).
# This file builds the policy engine, the role that stands for the agents and the
# Cedar policies. The gateway is switched over to the rulebook in a second pull
# request, so the rules exist and are validated before they decide anything.
# Everything that is not explicitly allowed is denied.

resource "aws_bedrockagentcore_policy_engine" "main" {
  name        = "guarded_on_call_policy_engine"
  description = "Rulebook for the guarded on-call gateway"
}

# The gateway's own role must be allowed to ask the policy engine. Without these
# three actions every call is denied once the engine is attached. The gateway
# address ends in a wildcard so that the gateway can depend on this policy
# without a circular reference. This account has one gateway.
data "aws_iam_policy_document" "gateway_policy_engine" {
  statement {
    sid       = "ReadThePolicyEngine"
    actions   = ["bedrock-agentcore:GetPolicyEngine"]
    resources = [aws_bedrockagentcore_policy_engine.main.policy_engine_arn]
  }

  statement {
    sid     = "AskThePolicyEngine"
    actions = ["bedrock-agentcore:AuthorizeAction", "bedrock-agentcore:PartiallyAuthorizeActions"]
    resources = [
      aws_bedrockagentcore_policy_engine.main.policy_engine_arn,
      "arn:aws:bedrock-agentcore:${var.region}:${data.aws_caller_identity.tools.account_id}:gateway/*",
    ]
  }
}

resource "aws_iam_role_policy" "gateway_policy_engine" {
  name   = "ask-the-policy-engine"
  role   = aws_iam_role.gateway.id
  policy = data.aws_iam_policy_document.gateway_policy_engine.json
}

# The role that stands for the agents. For now only the builder role may take it,
# so that the rules can be tested. Stage 7 adds the agent runtime as a second way in.
data "aws_iam_policy_document" "agent_trust" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${data.aws_caller_identity.tools.account_id}:role/guarded-builder-role"]
    }
  }
}

resource "aws_iam_role" "agent" {
  name               = "guarded-agent-role"
  assume_role_policy = data.aws_iam_policy_document.agent_trust.json
}

# The only thing the agent role may do by itself: call this one gateway.
data "aws_iam_policy_document" "agent" {
  statement {
    sid       = "CallTheGateway"
    actions   = ["bedrock-agentcore:InvokeGateway"]
    resources = [aws_bedrockagentcore_gateway.main.gateway_arn]
  }
}

resource "aws_iam_role_policy" "agent" {
  name   = "call-the-gateway"
  role   = aws_iam_role.agent.id
  policy = data.aws_iam_policy_document.agent.json
}

locals {
  # The caller is matched by role name. The account part of the address is a
  # wildcard, so no account number is written in this file. Both forms of the
  # address are accepted: with and without the session name.
  # Two roles count as the agents: the agent role (the builder takes it for tests) and the runtime role
  # of the hosted agents (Stage 9).
  # Also the ECS task role of the hosted agents (agents_ecs.tf).
  agent_is_caller = "(principal.id like \"arn:aws:sts::*:assumed-role/guarded-agent-role\" || principal.id like \"arn:aws:sts::*:assumed-role/guarded-agent-role/*\" || principal.id like \"arn:aws:sts::*:assumed-role/guarded-runtime-role\" || principal.id like \"arn:aws:sts::*:assumed-role/guarded-runtime-role/*\" || principal.id like \"arn:aws:sts::*:assumed-role/guarded-agents-task-role\" || principal.id like \"arn:aws:sts::*:assumed-role/guarded-agents-task-role/*\")"
  gateway_address = aws_bedrockagentcore_gateway.main.gateway_arn
}

# Rule 1: the agent role may use the five read tools.
resource "aws_bedrockagentcore_policy" "allow_read_tools" {
  policy_engine_id = aws_bedrockagentcore_policy_engine.main.policy_engine_id
  name             = "allow_read_tools"
  description      = "The agent role may use the five read tools"

  definition {
    cedar {
      statement = <<-EOT
        permit (
          principal is AgentCore::IamEntity,
          action in [
            AgentCore::Action::"readtools___get_service_state",
            AgentCore::Action::"readtools___get_recent_logs",
            AgentCore::Action::"readtools___get_metrics",
            AgentCore::Action::"readtools___list_revisions",
            AgentCore::Action::"readtools___get_runbook"
          ],
          resource == AgentCore::Gateway::"${local.gateway_address}"
        ) when {
          ${local.agent_is_caller}
        };
      EOT
    }
  }

  depends_on = [aws_bedrockagentcore_gateway_target.read_tools]
}

# Rule 2: the agent role may ask for a rollback, only for the patient service.
resource "aws_bedrockagentcore_policy" "allow_rollback_patient_only" {
  policy_engine_id = aws_bedrockagentcore_policy_engine.main.policy_engine_id
  name             = "allow_rollback_patient_only"
  description      = "The agent role may roll back the patient service and nothing else"

  definition {
    cedar {
      statement = <<-EOT
        permit (
          principal is AgentCore::IamEntity,
          action == AgentCore::Action::"rollbacktool___rollback_service",
          resource == AgentCore::Gateway::"${local.gateway_address}"
        ) when {
          ${local.agent_is_caller} &&
          context.input.service == "guarded-on-call-patient"
        };
      EOT
    }
  }

  depends_on = [aws_bedrockagentcore_gateway_target.rollback_tool]
}

# Rule 3: the agent role may ask for a restart, only for the patient service.
resource "aws_bedrockagentcore_policy" "allow_restart_patient_only" {
  policy_engine_id = aws_bedrockagentcore_policy_engine.main.policy_engine_id
  name             = "allow_restart_patient_only"
  description      = "The agent role may restart the patient service and nothing else"

  definition {
    cedar {
      statement = <<-EOT
        permit (
          principal is AgentCore::IamEntity,
          action == AgentCore::Action::"restarttool___restart_task",
          resource == AgentCore::Gateway::"${local.gateway_address}"
        ) when {
          ${local.agent_is_caller} &&
          context.input.service == "guarded-on-call-patient"
        };
      EOT
    }
  }

  depends_on = [aws_bedrockagentcore_gateway_target.restart_tool]
}

output "policy_engine_id" {
  value = aws_bedrockagentcore_policy_engine.main.policy_engine_id
}
