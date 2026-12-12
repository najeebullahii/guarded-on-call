# The platform for the agents (Stage 9, part 1): the image repository, the role that the agents' runtime will
# run as, and the CI role that will push the agents' image. The runtime itself, the stream and the starter
# function come in later pull requests.

locals {
  # AgentCore allows letters, digits and underscores in a runtime name.
  agents_runtime_name = "guarded_on_call_agents"
}

resource "aws_ecr_repository" "agents" {
  name                 = "guarded-on-call-agents"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "agents" {
  repository = aws_ecr_repository.agents.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "keep the last 10 images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 10
      }
      action = { type = "expire" }
    }]
  })
}

# The role of the hosted agents. Only the AgentCore service of this account can take it.
# Any code inside the runtime can read this role's credentials, so it holds only what the agents need:
# pull their image, write their logs, read the Gemini key, call the gateway and the approval function,
# and read and update the one incident item. It cannot approve, delete or write anything else.
data "aws_iam_policy_document" "runtime_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["bedrock-agentcore.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.tools.account_id]
    }
    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:aws:bedrock-agentcore:${var.region}:${data.aws_caller_identity.tools.account_id}:*"]
    }
  }
}

resource "aws_iam_role" "runtime" {
  name               = "guarded-runtime-role"
  assume_role_policy = data.aws_iam_policy_document.runtime_trust.json
}

# The "*" resources below are required by AWS for the ECR login token, the traces and the metrics.
#trivy:ignore:AVD-AWS-0057
data "aws_iam_policy_document" "runtime" {
  statement {
    sid       = "PullTheAgentsImage"
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources = [aws_ecr_repository.agents.arn]
  }
  statement {
    sid       = "EcrLogin"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid       = "OwnLogGroups"
    actions   = ["logs:CreateLogGroup", "logs:DescribeLogStreams"]
    resources = ["arn:aws:logs:${var.region}:${data.aws_caller_identity.tools.account_id}:log-group:/aws/bedrock-agentcore/runtimes/*"]
  }
  statement {
    sid       = "FindLogGroups"
    actions   = ["logs:DescribeLogGroups"]
    resources = ["arn:aws:logs:${var.region}:${data.aws_caller_identity.tools.account_id}:log-group:*"]
  }
  statement {
    sid       = "OwnLogStreams"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["arn:aws:logs:${var.region}:${data.aws_caller_identity.tools.account_id}:log-group:/aws/bedrock-agentcore/runtimes/*:log-stream:*"]
  }
  statement {
    sid       = "LogGroupPolicyOfTheRuntime"
    actions   = ["logs:PutResourcePolicy"]
    resources = ["arn:aws:logs:${var.region}:${data.aws_caller_identity.tools.account_id}:log-group:/aws/bedrock-agentcore/runtimes/${local.agents_runtime_name}-*"]
  }
  statement {
    sid       = "Traces"
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets"]
    resources = ["*"]
  }
  statement {
    sid       = "MetricsOfTheRuntimeOnly"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = ["bedrock-agentcore"]
    }
  }
  statement {
    sid     = "WorkloadAccessToken"
    actions = ["bedrock-agentcore:GetWorkloadAccessToken"]
    resources = [
      "arn:aws:bedrock-agentcore:${var.region}:${data.aws_caller_identity.tools.account_id}:workload-identity-directory/default",
      "arn:aws:bedrock-agentcore:${var.region}:${data.aws_caller_identity.tools.account_id}:workload-identity-directory/default/workload-identity/${local.agents_runtime_name}-*",
    ]
  }
  statement {
    sid       = "ReadTheGeminiKey"
    actions   = ["ssm:GetParameter"]
    resources = [aws_ssm_parameter.gemini_api_key.arn]
  }
  statement {
    sid       = "CallTheApprovalFunction"
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.approvals.arn]
  }
  statement {
    sid       = "CallTheGateway"
    actions   = ["bedrock-agentcore:InvokeGateway"]
    resources = [aws_bedrockagentcore_gateway.main.gateway_arn]
  }
  statement {
    sid       = "ReadAndUpdateTheIncidentItem"
    actions   = ["dynamodb:GetItem", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.incidents.arn]
  }
}

resource "aws_iam_role_policy" "runtime" {
  name   = "agents-runtime"
  role   = aws_iam_role.runtime.id
  policy = data.aws_iam_policy_document.runtime.json
}

# The CI role that pushes the agents' image. Only the main branch can take it.
data "aws_iam_policy_document" "agents_ci_trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [data.aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:sub"
      values   = ["${var.github_subject_prefix}:ref:refs/heads/main"]
    }
  }
}

resource "aws_iam_role" "agents_ci" {
  name               = "guarded-ci-agents"
  assume_role_policy = data.aws_iam_policy_document.agents_ci_trust.json
}

# AWS requires the "*" resource for the ECR login token.
#trivy:ignore:AVD-AWS-0057
data "aws_iam_policy_document" "agents_ci" {
  statement {
    sid       = "EcrLogin"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid = "EcrPushAndRead"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:CompleteLayerUpload",
      "ecr:DescribeImages",
      "ecr:GetDownloadUrlForLayer",
      "ecr:InitiateLayerUpload",
      "ecr:PutImage",
      "ecr:UploadLayerPart",
    ]
    resources = [aws_ecr_repository.agents.arn]
  }
  statement {
    sid       = "TaskDefinitions"
    actions   = ["ecs:DescribeTaskDefinition", "ecs:RegisterTaskDefinition"]
    resources = ["*"]
  }
  statement {
    sid       = "DeployAgentsService"
    actions   = ["ecs:UpdateService", "ecs:DescribeServices"]
    resources = [aws_ecs_service.agents.id]
  }
  statement {
    sid       = "PassTheTaskRoles"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.patient_exec.arn, aws_iam_role.agents_task.arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["ecs-tasks.amazonaws.com"]
    }
  }
  statement {
    sid       = "TagVerifiedRevisions"
    actions   = ["ecs:TagResource"]
    resources = ["arn:aws:ecs:${var.region}:*:task-definition/${aws_ecs_task_definition.agents.family}:*"]
  }
}

resource "aws_iam_role_policy" "agents_ci" {
  name   = "push-agents-image"
  role   = aws_iam_role.agents_ci.id
  policy = data.aws_iam_policy_document.agents_ci.json
}

output "agents_ecr_repository_url" {
  value = aws_ecr_repository.agents.repository_url
}

output "agents_runtime_role_arn" {
  value = aws_iam_role.runtime.arn
}

output "agents_ci_role_arn" {
  value = aws_iam_role.agents_ci.arn
}
