# One dashboard and three alarms for the agents (Stage 10). The agents' metrics come from the log line they print
# after each incident. The policy decisions come from AgentCore. The alarms have no action: they are shown on the
# dashboard only. Their names do not start with "guarded-patient-", so they can never wake the dispatcher.

locals {
  alarm_arn_prefix = "arn:aws:cloudwatch:${var.region}:${data.aws_caller_identity.tools.account_id}:alarm:"
  agent_metric     = ["GuardedOnCall", "Incidents", "Service", "agents"]
}

resource "aws_cloudwatch_metric_alarm" "agents_errors" {
  alarm_name          = "guarded-agents-errors"
  alarm_description   = "An incident ended in an error or crashed."
  namespace           = "GuardedOnCall"
  metric_name         = "Errors"
  dimensions          = { Service = "agents" }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}

resource "aws_cloudwatch_metric_alarm" "agents_limit_hits" {
  alarm_name          = "guarded-agents-limit-hits"
  alarm_description   = "An agent reached its step limit."
  namespace           = "GuardedOnCall"
  metric_name         = "LimitHits"
  dimensions          = { Service = "agents" }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}

resource "aws_cloudwatch_metric_alarm" "policy_denials" {
  alarm_name        = "guarded-policy-denials"
  alarm_description = "The gateway policy refused a tool call."
  namespace         = "AWS/Bedrock-AgentCore"
  metric_name       = "DenyDecisions"
  dimensions = {
    TargetResource = aws_bedrockagentcore_gateway.main.gateway_id
    OperationName  = "AuthorizeAction"
  }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}

resource "aws_cloudwatch_dashboard" "main" {
  dashboard_name = "guarded-on-call"
  dashboard_body = jsonencode({
    widgets = [
      {
        type = "alarm", x = 0, y = 0, width = 24, height = 3
        properties = {
          title = "Alarms"
          alarms = [for name in [
            aws_cloudwatch_metric_alarm.agents_errors.alarm_name,
            aws_cloudwatch_metric_alarm.agents_limit_hits.alarm_name,
            aws_cloudwatch_metric_alarm.policy_denials.alarm_name,
            aws_cloudwatch_metric_alarm.patient_errors.alarm_name,
            aws_cloudwatch_metric_alarm.patient_cpu_high.alarm_name,
            aws_cloudwatch_metric_alarm.patient_memory_high.alarm_name,
          ] : "${local.alarm_arn_prefix}${name}"]
        }
      },
      {
        type = "metric", x = 0, y = 3, width = 12, height = 6
        properties = {
          title   = "Incidents and errors", region = var.region, view = "timeSeries", stat = "Sum", period = 300
          metrics = [local.agent_metric, ["GuardedOnCall", "Errors", "Service", "agents"]]
        }
      },
      {
        type = "metric", x = 12, y = 3, width = 12, height = 6
        properties = {
          title   = "Seconds per incident", region = var.region, view = "timeSeries", stat = "Maximum", period = 300
          metrics = [["GuardedOnCall", "Seconds", "Service", "agents"]]
        }
      },
      {
        type = "metric", x = 0, y = 9, width = 12, height = 6
        properties = {
          title   = "Tokens", region = var.region, view = "timeSeries", stat = "Sum", period = 300
          metrics = [["GuardedOnCall", "InputTokens", "Service", "agents"], ["GuardedOnCall", "OutputTokens", "Service", "agents"]]
        }
      },
      {
        type = "metric", x = 12, y = 9, width = 12, height = 6
        properties = {
          title   = "Model calls, tool calls, limit hits", region = var.region, view = "timeSeries", stat = "Sum", period = 300
          metrics = [["GuardedOnCall", "ModelCalls", "Service", "agents"], ["GuardedOnCall", "ToolCalls", "Service", "agents"], ["GuardedOnCall", "LimitHits", "Service", "agents"]]
        }
      },
      {
        type = "metric", x = 0, y = 15, width = 12, height = 6
        properties = {
          title = "Policy decisions of the gateway", region = var.region, view = "timeSeries", stat = "Sum", period = 300
          metrics = [
            ["AWS/Bedrock-AgentCore", "DenyDecisions", "OperationName", "AuthorizeAction", "TargetResource", aws_bedrockagentcore_gateway.main.gateway_id],
            [{ id = "allow", expression = "SEARCH('{AWS/Bedrock-AgentCore,Mode,OperationName,TargetResource,ToolName} MetricName=\"AllowDecisions\"', 'Sum', 300)" }],
          ]
        }
      },
      {
        type = "metric", x = 12, y = 15, width = 12, height = 6
        properties = {
          title = "Patient: CPU, memory and error lines", region = var.region, view = "timeSeries", stat = "Average", period = 60
          metrics = [
            ["AWS/ECS", "CPUUtilization", "ClusterName", aws_ecs_cluster.main.name, "ServiceName", aws_ecs_service.patient.name],
            ["AWS/ECS", "MemoryUtilization", "ClusterName", aws_ecs_cluster.main.name, "ServiceName", aws_ecs_service.patient.name],
            ["GuardedOnCall", "PatientErrors", { stat = "Sum", yAxis = "right" }],
          ]
        }
      },
    ]
  })
}

output "dashboard_name" {
  value = aws_cloudwatch_dashboard.main.dashboard_name
}
