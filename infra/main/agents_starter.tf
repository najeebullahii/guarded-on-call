# The starter (Stage 9). A change in the incidents table whose new status is "requested" starts ONE wake up of the
# hosted agents. The function can do one thing: call the runtime. It cannot read the table; it only receives the
# stream records. All of it exists only while the runtime exists (variable create_agents_runtime), because it needs
# the runtime's address; the stream itself is always on (see dispatcher.tf).

data "archive_file" "starter" {
  count            = var.create_agents_runtime ? 1 : 0
  type             = "zip"
  source_dir       = "${path.module}/../../tools/starter"
  output_path      = "${path.module}/starter_fn.zip"
  excludes         = ["__pycache__", "__pycache__/**", "**/*.pyc"]
  output_file_mode = "0644"
}

resource "aws_cloudwatch_log_group" "starter" {
  count             = var.create_agents_runtime ? 1 : 0
  name              = "/aws/lambda/guarded-starter"
  retention_in_days = 3
}

resource "aws_iam_role" "starter" {
  count              = var.create_agents_runtime ? 1 : 0
  name               = "guarded-starter"
  assume_role_policy = data.aws_iam_policy_document.write_tools_trust.json
}

data "aws_iam_policy_document" "starter" {
  count = var.create_agents_runtime ? 1 : 0

  statement {
    sid       = "OwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.starter[0].arn}:*"]
  }

  statement {
    sid       = "ReadTheIncidentsStream"
    actions   = ["dynamodb:DescribeStream", "dynamodb:GetRecords", "dynamodb:GetShardIterator", "dynamodb:ListStreams"]
    resources = [aws_dynamodb_table.incidents.stream_arn]
  }

  statement {
    sid     = "WakeTheRuntimeOnly"
    actions = ["bedrock-agentcore:InvokeAgentRuntime"]
    resources = [
      aws_bedrockagentcore_agent_runtime.agents[0].agent_runtime_arn,
      "${aws_bedrockagentcore_agent_runtime.agents[0].agent_runtime_arn}/runtime-endpoint/DEFAULT",
    ]
  }
}

resource "aws_iam_role_policy" "starter" {
  count  = var.create_agents_runtime ? 1 : 0
  name   = "starter"
  role   = aws_iam_role.starter[0].id
  policy = data.aws_iam_policy_document.starter[0].json
}

resource "aws_lambda_function" "starter" {
  count            = var.create_agents_runtime ? 1 : 0
  function_name    = "guarded-starter"
  description      = "Wakes the hosted agents when the incidents table gets a new investigation request"
  role             = aws_iam_role.starter[0].arn
  handler          = "starter.lambda_handler"
  runtime          = "python3.14"
  architectures    = ["arm64"]
  timeout          = 60
  memory_size      = 128
  filename         = data.archive_file.starter[0].output_path
  source_code_hash = data.archive_file.starter[0].output_base64sha256

  environment {
    variables = {
      AGENT_RUNTIME_ARN = aws_bedrockagentcore_agent_runtime.agents[0].agent_runtime_arn
    }
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.starter[0].name
  }

  depends_on = [aws_iam_role_policy.starter]
}

# Only new requests: the function runs for records whose new status is "requested" (the claim and the close of the
# runtime change the status and are ignored). One record per call, two retries, nothing older than five minutes.
resource "aws_lambda_event_source_mapping" "starter" {
  count                         = var.create_agents_runtime ? 1 : 0
  event_source_arn              = aws_dynamodb_table.incidents.stream_arn
  function_name                 = aws_lambda_function.starter[0].arn
  starting_position             = "LATEST"
  batch_size                    = 1
  maximum_retry_attempts        = 2
  maximum_record_age_in_seconds = 300

  filter_criteria {
    filter {
      pattern = jsonencode({
        eventName = ["INSERT", "MODIFY"]
        dynamodb  = { NewImage = { status = { S = ["requested"] } } }
      })
    }
  }

  depends_on = [aws_iam_role_policy.starter]
}

output "agents_starter_function_name" {
  value = one(aws_lambda_function.starter[*].function_name)
}
