# Probe (pull request C, first part): copies the patient's ECS events into a log group
# so that we can read what ECS says for each kind of start failure.

resource "aws_cloudwatch_log_group" "ecs_probe" {
  name              = "/aws/events/guarded-on-call-ecs-probe"
  retention_in_days = 3
}

# EventBridge may write to this one log group only.
resource "aws_cloudwatch_log_resource_policy" "ecs_probe" {
  policy_name = "guarded-ecs-events-probe"
  policy_document = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "EventsToTheProbeLogGroup"
      Effect    = "Allow"
      Principal = { Service = ["events.amazonaws.com", "delivery.logs.amazonaws.com"] }
      Action    = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource  = "${aws_cloudwatch_log_group.ecs_probe.arn}:*"
    }]
  })
}

resource "aws_cloudwatch_event_rule" "ecs_probe" {
  name        = "guarded-ecs-events-probe"
  description = "Copies the ECS events of the patient service and its tasks into a log group (probe)."
  event_pattern = jsonencode({
    source        = ["aws.ecs"]
    "detail-type" = ["ECS Service Action", "ECS Deployment State Change", "ECS Task State Change"]
    "$or" = [
      { detail = { clusterArn = [aws_ecs_cluster.main.arn] } },
      { resources = [aws_ecs_service.patient.id] }
    ]
  })
}

resource "aws_cloudwatch_event_target" "ecs_probe" {
  rule       = aws_cloudwatch_event_rule.ecs_probe.name
  target_id  = "probe-log-group"
  arn        = aws_cloudwatch_log_group.ecs_probe.arn
  depends_on = [aws_cloudwatch_log_resource_policy.ecs_probe]
}
