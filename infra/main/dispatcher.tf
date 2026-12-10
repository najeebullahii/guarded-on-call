# The dispatcher: it decides whether an ECS event or an alarm is an early sign that the patient is failing,
# and it records ONE investigation request for each incident. It can only write to the incidents table.
# It has no permission on ECS, on the approvals table or on the approval function, so it can ask for an
# investigation but can never act.
# The incidents table holds one lock item for the service. The expiry field is also the time to live field.

resource "aws_dynamodb_table" "incidents" {
  name         = "guarded-on-call-incidents"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "incident_id"

  # The stream feeds the starter (agents_starter.tf). The view type "new image" is enough: the starter only
  # looks at the new status.
  stream_enabled   = true
  stream_view_type = "NEW_IMAGE"

  attribute {
    name = "incident_id"
    type = "S"
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }
}

data "archive_file" "dispatcher" {
  type             = "zip"
  source_dir       = "${path.module}/../../tools/dispatcher"
  output_path      = "${path.module}/dispatcher_fn.zip"
  excludes         = ["__pycache__", "__pycache__/**", "**/*.pyc"]
  output_file_mode = "0644"
}

resource "aws_cloudwatch_log_group" "dispatcher" {
  name              = "/aws/lambda/guarded-dispatcher"
  retention_in_days = 3
}

resource "aws_iam_role" "dispatcher" {
  name               = "guarded-dispatcher"
  assume_role_policy = data.aws_iam_policy_document.write_tools_trust.json
}

data "aws_iam_policy_document" "dispatcher" {
  statement {
    sid       = "OwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.dispatcher.arn}:*"]
  }

  statement {
    sid       = "WriteTheIncidentsTableOnly"
    actions   = ["dynamodb:PutItem"]
    resources = [aws_dynamodb_table.incidents.arn]
  }
}

resource "aws_iam_role_policy" "dispatcher" {
  name   = "dispatcher"
  role   = aws_iam_role.dispatcher.id
  policy = data.aws_iam_policy_document.dispatcher.json
}

resource "aws_lambda_function" "dispatcher" {
  function_name    = "guarded-dispatcher"
  description      = "Decides whether an event is an early sign of a failing patient and records one investigation request for each incident"
  role             = aws_iam_role.dispatcher.arn
  handler          = "dispatcher.lambda_handler"
  runtime          = "python3.14"
  architectures    = ["arm64"]
  timeout          = 10
  memory_size      = 128
  filename         = data.archive_file.dispatcher.output_path
  source_code_hash = data.archive_file.dispatcher.output_base64sha256

  environment {
    variables = {
      INCIDENTS_TABLE = aws_dynamodb_table.incidents.name
      SERVICE         = local.tools_service_name
      CLUSTER         = aws_ecs_cluster.main.name
      ALARM_PREFIX    = "guarded-patient-"
      LOCK_SECONDS    = "1800"
    }
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.dispatcher.name
  }

  depends_on = [aws_iam_role_policy.dispatcher]
}

# The early signs, as seen in the probe (see the build log). Each branch names the cluster, so no other
# cluster in the account can wake the function. The function checks again, and it ignores anything else.
resource "aws_cloudwatch_event_rule" "dispatcher" {
  name        = "guarded-dispatcher"
  description = "Early signs that the patient is failing: service warnings and errors, a failed deployment, a task that exited or failed its health check, and the patient alarms."
  event_pattern = jsonencode({
    "$or" = [
      {
        source        = ["aws.ecs"]
        "detail-type" = ["ECS Service Action"]
        detail        = { clusterArn = [aws_ecs_cluster.main.arn], eventType = ["WARN", "ERROR"] }
      },
      {
        source        = ["aws.ecs"]
        "detail-type" = ["ECS Deployment State Change"]
        detail        = { clusterArn = [aws_ecs_cluster.main.arn], eventName = ["SERVICE_DEPLOYMENT_FAILED"] }
      },
      {
        source        = ["aws.ecs"]
        "detail-type" = ["ECS Task State Change"]
        detail        = { clusterArn = [aws_ecs_cluster.main.arn], desiredStatus = ["STOPPED"], stopCode = ["EssentialContainerExited"] }
      },
      {
        source        = ["aws.ecs"]
        "detail-type" = ["ECS Task State Change"]
        detail        = { clusterArn = [aws_ecs_cluster.main.arn], desiredStatus = ["STOPPED"], stoppedReason = [{ prefix = "Task failed container health checks" }] }
      },
      {
        source        = ["aws.cloudwatch"]
        "detail-type" = ["CloudWatch Alarm State Change"]
        detail = {
          alarmName = [
            aws_cloudwatch_metric_alarm.patient_errors.alarm_name,
            aws_cloudwatch_metric_alarm.patient_cpu_high.alarm_name,
            aws_cloudwatch_metric_alarm.patient_memory_high.alarm_name,
          ]
          state = { value = ["ALARM"] }
        }
      },
    ]
  })
}

resource "aws_cloudwatch_event_target" "dispatcher" {
  rule      = aws_cloudwatch_event_rule.dispatcher.name
  target_id = "dispatcher-function"
  arn       = aws_lambda_function.dispatcher.arn
}

resource "aws_lambda_permission" "dispatcher_rule" {
  statement_id  = "AllowTheRule"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.dispatcher.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.dispatcher.arn
}

output "incidents_table_name" {
  value = aws_dynamodb_table.incidents.name
}

output "dispatcher_function_name" {
  value = aws_lambda_function.dispatcher.function_name
}
