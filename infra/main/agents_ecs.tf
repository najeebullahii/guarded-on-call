# The hosted agents on ECS Fargate (Stage 9, Plan B). One task runs the signed image in poll mode
# (HOST_MODE=poll): it reads the incident item by itself, so it needs no inbound traffic and no wake up.
# The service starts at 0 tasks so that nothing is billed until it is switched on. Later image changes are
# made by the workflow, so the service ignores the task definition and the count after it exists.

locals {
  agents_ecs_image = "${aws_ecr_repository.agents.repository_url}@sha256:cdeb1e824a7bd22d580b5bb76aabab712916eb760c257cf5cacd57fbfcbfccfb"
}

resource "aws_cloudwatch_log_group" "agents" {
  name              = "/ecs/guarded-on-call-agents"
  retention_in_days = 3
}

# The role the agents' code runs as. It holds only what an incident needs. It cannot approve or delete.
resource "aws_iam_role" "agents_task" {
  name               = "guarded-agents-task-role"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_trust.json
}

data "aws_iam_policy_document" "agents_task" {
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

resource "aws_iam_role_policy" "agents_task" {
  name   = "agents-task"
  role   = aws_iam_role.agents_task.id
  policy = data.aws_iam_policy_document.agents_task.json
}

#trivy:ignore:AVD-AWS-0104
resource "aws_security_group" "agents" {
  name        = "guarded-agents"
  description = "No inbound traffic. Outbound is open to reach AWS APIs and the Gemini API without a NAT gateway."
  vpc_id      = data.aws_vpc.default.id

  egress {
    description = "AWS APIs, the Gemini API, image pull and logs"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_ecs_task_definition" "agents" {
  family                   = "guarded-on-call-agents"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 1024
  execution_role_arn       = aws_iam_role.patient_exec.arn
  task_role_arn            = aws_iam_role.agents_task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  container_definitions = jsonencode([{
    name      = "agents"
    image     = local.agents_ecs_image
    essential = true
    environment = [
      { name = "GATEWAY_URL", value = aws_bedrockagentcore_gateway.main.gateway_url },
      { name = "HOST_MODE", value = "poll" },
    ]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.agents.name
        awslogs-region        = var.region
        awslogs-stream-prefix = "agents"
      }
    }
  }])
}

resource "aws_ecs_service" "agents" {
  name            = "guarded-on-call-agents"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.agents.arn
  desired_count   = 0
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = data.aws_subnets.default.ids
    security_groups  = [aws_security_group.agents.id]
    assign_public_ip = true
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = false
  }

  lifecycle {
    ignore_changes = [task_definition, desired_count]
  }

  depends_on = [aws_iam_role_policy.agents_task]
}

output "agents_service_name" {
  value = aws_ecs_service.agents.name
}

output "agents_task_role_arn" {
  value = aws_iam_role.agents_task.arn
}
