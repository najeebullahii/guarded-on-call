# The two tools that change things: rollback_service and restart_task.
# Two functions, two roles. Each role can only do what its function needs, on the one patient service.
# The code lives in tools/write. Nothing can reach these functions until the gateway exists.

data "archive_file" "write_tools" {
  type             = "zip"
  source_dir       = "${path.module}/../../tools/write"
  output_path      = "${path.module}/write_tools.zip"
  excludes         = ["__pycache__", "__pycache__/**", "**/*.pyc"]
  output_file_mode = "0644"
}

data "aws_iam_policy_document" "write_tools_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

# ---------- rollback_service ----------

resource "aws_cloudwatch_log_group" "rollback_tool" {
  name              = "/aws/lambda/guarded-rollback-tool"
  retention_in_days = 3
}

resource "aws_iam_role" "rollback_tool" {
  name               = "guarded-rollback-tool"
  assume_role_policy = data.aws_iam_policy_document.write_tools_trust.json
}

data "aws_iam_policy_document" "rollback_tool" {
  statement {
    sid       = "OwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.rollback_tool.arn}:*"]
  }

  statement {
    sid       = "UseUpOneApproval"
    actions   = ["dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.approvals.arn]
  }

  statement {
    sid       = "ChangeOnlyThePatientService"
    actions   = ["ecs:DescribeServices", "ecs:UpdateService"]
    resources = [aws_ecs_service.patient.id]
  }

  # These two actions cannot be limited to one resource, and they only read.
  statement {
    sid       = "ReadTaskDefinitions"
    actions   = ["ecs:ListTaskDefinitions", "ecs:DescribeTaskDefinition"]
    resources = ["*"]
  }

  # Moving the service to another revision hands that revision's execution role to ECS again.
  # Only this one role, and only to ECS tasks.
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
}

resource "aws_iam_role_policy" "rollback_tool" {
  name   = "rollback-tool"
  role   = aws_iam_role.rollback_tool.id
  policy = data.aws_iam_policy_document.rollback_tool.json
}

resource "aws_lambda_function" "rollback_tool" {
  function_name    = "guarded-rollback-tool"
  description      = "Roll the patient service back to the newest earlier revision verified by the pipeline"
  role             = aws_iam_role.rollback_tool.arn
  handler          = "rollback.lambda_handler"
  runtime          = "python3.14"
  architectures    = ["arm64"]
  timeout          = 30
  memory_size      = 256
  filename         = data.archive_file.write_tools.output_path
  source_code_hash = data.archive_file.write_tools.output_base64sha256

  environment {
    variables = {
      CLUSTER         = local.tools_cluster_name
      SERVICE         = local.tools_service_name
      FAMILY          = local.tools_service_name
      APPROVALS_TABLE = aws_dynamodb_table.approvals.name
    }
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.rollback_tool.name
  }

  depends_on = [aws_iam_role_policy.rollback_tool]
}

# ---------- restart_task ----------

resource "aws_cloudwatch_log_group" "restart_tool" {
  name              = "/aws/lambda/guarded-restart-tool"
  retention_in_days = 3
}

resource "aws_iam_role" "restart_tool" {
  name               = "guarded-restart-tool"
  assume_role_policy = data.aws_iam_policy_document.write_tools_trust.json
}

data "aws_iam_policy_document" "restart_tool" {
  statement {
    sid       = "OwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.restart_tool.arn}:*"]
  }

  statement {
    sid       = "UseUpOneApproval"
    actions   = ["dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.approvals.arn]
  }

  statement {
    sid       = "ChangeOnlyThePatientService"
    actions   = ["ecs:DescribeServices", "ecs:UpdateService"]
    resources = [aws_ecs_service.patient.id]
  }
}

resource "aws_iam_role_policy" "restart_tool" {
  name   = "restart-tool"
  role   = aws_iam_role.restart_tool.id
  policy = data.aws_iam_policy_document.restart_tool.json
}

resource "aws_lambda_function" "restart_tool" {
  function_name    = "guarded-restart-tool"
  description      = "Restart the patient service by starting a new deployment of the same revision"
  role             = aws_iam_role.restart_tool.arn
  handler          = "restart.lambda_handler"
  runtime          = "python3.14"
  architectures    = ["arm64"]
  timeout          = 30
  memory_size      = 256
  filename         = data.archive_file.write_tools.output_path
  source_code_hash = data.archive_file.write_tools.output_base64sha256

  environment {
    variables = {
      CLUSTER         = local.tools_cluster_name
      SERVICE         = local.tools_service_name
      FAMILY          = local.tools_service_name
      APPROVALS_TABLE = aws_dynamodb_table.approvals.name
    }
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.restart_tool.name
  }

  depends_on = [aws_iam_role_policy.restart_tool]
}

output "rollback_tool_function_name" {
  value = aws_lambda_function.rollback_tool.function_name
}

output "restart_tool_function_name" {
  value = aws_lambda_function.restart_tool.function_name
}
