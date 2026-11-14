data "aws_iam_policy_document" "patient_ci_trust" {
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

resource "aws_iam_role" "patient_ci" {
  name               = "guarded-ci-patient"
  assume_role_policy = data.aws_iam_policy_document.patient_ci_trust.json
}

# AWS requires the "*" resource for the ECR login token and for registering task definitions.
#trivy:ignore:AVD-AWS-0057
data "aws_iam_policy_document" "patient_ci" {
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
    resources = [aws_ecr_repository.patient.arn]
  }
  statement {
    sid       = "TaskDefinitions"
    actions   = ["ecs:DescribeTaskDefinition", "ecs:RegisterTaskDefinition"]
    resources = ["*"]
  }
  statement {
    sid       = "DeployPatientService"
    actions   = ["ecs:UpdateService", "ecs:DescribeServices"]
    resources = [aws_ecs_service.patient.id]
  }
  statement {
    sid       = "PassTheExecutionRole"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.patient_exec.arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["ecs-tasks.amazonaws.com"]
    }
  }
  # Lets the pipeline mark a revision as verified (tags are written at registration).
  statement {
    sid       = "TagVerifiedRevisions"
    actions   = ["ecs:TagResource"]
    resources = ["arn:aws:ecs:${var.region}:*:task-definition/${aws_ecs_task_definition.patient.family}:*"]
  }
}

resource "aws_iam_role_policy" "patient_ci" {
  name   = "deploy-patient"
  role   = aws_iam_role.patient_ci.id
  policy = data.aws_iam_policy_document.patient_ci.json
}

output "patient_ci_role_arn" {
  value = aws_iam_role.patient_ci.arn
}