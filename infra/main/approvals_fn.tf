# The approval function: it proposes an action to a person, shows the confirmation page on the phone
# and records the decision. It can only touch the approvals table and two parameters.
# It has no permission on ECS at all, so it can record an approval but can never act.

locals {
  ntfy_topic_param    = "/guarded-on-call/ntfy-topic"
  approvals_url_param = "/guarded-on-call/approvals-url"
}

data "aws_caller_identity" "approvals_fn" {}

data "archive_file" "approvals_fn" {
  type             = "zip"
  source_dir       = "${path.module}/../../tools/approvals"
  output_path      = "${path.module}/approvals_fn.zip"
  excludes         = ["__pycache__", "__pycache__/**", "**/*.pyc"]
  output_file_mode = "0644"
}

# The phone topic works like a password. Terraform creates the parameter; the real value is set by hand
# and is never written in the repository. The placeholder is not a valid topic, so nothing is sent until it is set.
resource "aws_ssm_parameter" "ntfy_topic" {
  name        = local.ntfy_topic_param
  description = "ntfy topic for approval requests. It works like a password. The value is set by hand."
  type        = "SecureString"
  value       = "not set yet"

  lifecycle {
    ignore_changes = [value]
  }
}

# The web address of the function lives in a parameter, so that the function does not depend on its own address.
resource "aws_ssm_parameter" "approvals_url" {
  name        = local.approvals_url_param
  description = "Web address of the approval function."
  type        = "String"
  value       = aws_lambda_function_url.approvals.function_url
}

resource "aws_cloudwatch_log_group" "approvals_fn" {
  name              = "/aws/lambda/guarded-approvals"
  retention_in_days = 3
}

resource "aws_iam_role" "approvals_fn" {
  name               = "guarded-approvals"
  assume_role_policy = data.aws_iam_policy_document.write_tools_trust.json
}

data "aws_iam_policy_document" "approvals_fn" {
  statement {
    sid       = "OwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.approvals_fn.arn}:*"]
  }

  statement {
    sid       = "TheApprovalsTableOnly"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.approvals.arn]
  }

  # The address parameter is named by hand here: pointing at the resource would make a circle.
  statement {
    sid     = "ReadTheTwoParameters"
    actions = ["ssm:GetParameter"]
    resources = [
      aws_ssm_parameter.ntfy_topic.arn,
      "arn:aws:ssm:us-east-1:${data.aws_caller_identity.approvals_fn.account_id}:parameter${local.approvals_url_param}",
    ]
  }
}

resource "aws_iam_role_policy" "approvals_fn" {
  name   = "approvals-fn"
  role   = aws_iam_role.approvals_fn.id
  policy = data.aws_iam_policy_document.approvals_fn.json
}

resource "aws_lambda_function" "approvals" {
  function_name    = "guarded-approvals"
  description      = "Proposes an action to a person, shows the confirmation page and records the decision"
  role             = aws_iam_role.approvals_fn.arn
  handler          = "approvals.lambda_handler"
  runtime          = "python3.14"
  architectures    = ["arm64"]
  timeout          = 15
  memory_size      = 256
  filename         = data.archive_file.approvals_fn.output_path
  source_code_hash = data.archive_file.approvals_fn.output_base64sha256

  environment {
    variables = {
      APPROVALS_TABLE  = aws_dynamodb_table.approvals.name
      SERVICE          = local.tools_service_name
      NTFY_TOPIC_PARAM = local.ntfy_topic_param
      BASE_URL_PARAM   = local.approvals_url_param
    }
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.approvals_fn.name
  }

  depends_on = [aws_iam_role_policy.approvals_fn]
}

# The phone opens this address without signing in. The safety is in the token of the link, the short expiry
# and the single use. A public address needs both permissions, the second one only through the address.
resource "aws_lambda_function_url" "approvals" {
  function_name      = aws_lambda_function.approvals.function_name
  authorization_type = "NONE"
}

resource "aws_lambda_permission" "approvals_url" {
  statement_id           = "AllowTheUrl"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.approvals.function_name
  principal              = "*"
  function_url_auth_type = "NONE"
}

resource "aws_lambda_permission" "approvals_url_invoke" {
  statement_id             = "AllowTheUrlToInvoke"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.approvals.function_name
  principal                = "*"
  invoked_via_function_url = true
}

output "approvals_function_name" {
  value = aws_lambda_function.approvals.function_name
}
