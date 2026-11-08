# Read only tools for the agents. One Lambda function, added behind AgentCore Gateway in a later step.
# The code lives in tools/read. Nothing in this file can change the patient.

locals {
  tools_cluster_name = "guarded-on-call"
  tools_service_name = "guarded-on-call-patient"
  tools_alarm_names  = ["guarded-patient-memory-high", "guarded-patient-cpu-high", "guarded-patient-errors"]
}

data "aws_caller_identity" "tools" {}

data "archive_file" "read_tools" {
  type             = "zip"
  source_dir       = "${path.module}/../../tools/read"
  output_path      = "${path.module}/read_tools.zip"
  excludes         = ["__pycache__", "__pycache__/**", "**/*.pyc"]
  output_file_mode = "0644"
}

resource "aws_cloudwatch_log_group" "read_tools" {
  name              = "/aws/lambda/guarded-read-tools"
  retention_in_days = 3
}

data "aws_iam_policy_document" "read_tools_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "read_tools" {
  name               = "guarded-read-tools"
  assume_role_policy = data.aws_iam_policy_document.read_tools_trust.json
}

data "aws_iam_policy_document" "read_tools" {
  statement {
    sid       = "OwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.read_tools.arn}:*"]
  }

  statement {
    sid       = "ReadServiceState"
    actions   = ["ecs:DescribeServices"]
    resources = ["arn:aws:ecs:${var.region}:${data.aws_caller_identity.tools.account_id}:service/${local.tools_cluster_name}/${local.tools_service_name}"]
  }

  statement {
    sid       = "ReadTasksOfTheCluster"
    actions   = ["ecs:ListTasks", "ecs:DescribeTasks"]
    resources = ["*"]
    condition {
      test     = "ArnEquals"
      variable = "ecs:cluster"
      values   = ["arn:aws:ecs:${var.region}:${data.aws_caller_identity.tools.account_id}:cluster/${local.tools_cluster_name}"]
    }
  }

  # These two actions cannot be limited to one resource, so they allow all task definitions.
  statement {
    sid       = "ReadTaskDefinitions"
    actions   = ["ecs:ListTaskDefinitions", "ecs:DescribeTaskDefinition"]
    resources = ["*"]
  }

  statement {
    sid       = "ReadPatientLogs"
    actions   = ["logs:FilterLogEvents"]
    resources = ["${aws_cloudwatch_log_group.patient.arn}:*"]
  }

  # This action cannot be limited to one resource.
  statement {
    sid       = "ReadMetrics"
    actions   = ["cloudwatch:GetMetricData"]
    resources = ["*"]
  }

  statement {
    sid       = "ReadAlarms"
    actions   = ["cloudwatch:DescribeAlarms"]
    resources = [for name in local.tools_alarm_names : "arn:aws:cloudwatch:${var.region}:${data.aws_caller_identity.tools.account_id}:alarm:${name}"]
  }
}

resource "aws_iam_role_policy" "read_tools" {
  name   = "read-tools"
  role   = aws_iam_role.read_tools.id
  policy = data.aws_iam_policy_document.read_tools.json
}

resource "aws_lambda_function" "read_tools" {
  function_name    = "guarded-read-tools"
  description      = "Read only tools for the guarded on-call agents"
  role             = aws_iam_role.read_tools.arn
  handler          = "handler.lambda_handler"
  runtime          = "python3.14"
  architectures    = ["arm64"]
  timeout          = 30
  memory_size      = 256
  filename         = data.archive_file.read_tools.output_path
  source_code_hash = data.archive_file.read_tools.output_base64sha256

  environment {
    variables = {
      CLUSTER   = local.tools_cluster_name
      SERVICE   = local.tools_service_name
      FAMILY    = local.tools_service_name
      LOG_GROUP = aws_cloudwatch_log_group.patient.name
      ALARMS    = join(",", local.tools_alarm_names)
    }
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.read_tools.name
  }

  depends_on = [aws_iam_role_policy.read_tools]
}

output "read_tools_function_name" {
  value = aws_lambda_function.read_tools.function_name
}
