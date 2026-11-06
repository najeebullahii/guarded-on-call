data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
  filter {
    name   = "default-for-az"
    values = ["true"]
  }
}

resource "aws_ecr_repository" "patient" {
  name                 = "guarded-on-call-patient"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "patient" {
  repository = aws_ecr_repository.patient.name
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

resource "aws_cloudwatch_log_group" "patient" {
  name              = "/ecs/guarded-on-call-patient"
  retention_in_days = 3
}

data "aws_iam_policy_document" "ecs_tasks_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "patient_exec" {
  name               = "guarded-patient-exec"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_trust.json
}

resource "aws_iam_role_policy_attachment" "patient_exec" {
  role       = aws_iam_role.patient_exec.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

#trivy:ignore:AVD-AWS-0104
resource "aws_security_group" "patient" {
  name        = "guarded-patient"
  description = "No inbound traffic. Outbound is open so the task can pull its image and write logs without a NAT gateway."
  vpc_id      = data.aws_vpc.default.id

  egress {
    description = "Image pull and logs"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_ecs_cluster" "main" {
  name = "guarded-on-call"
}

resource "aws_ecs_task_definition" "patient" {
  family                   = "guarded-on-call-patient"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.patient_exec.arn

  container_definitions = jsonencode([{
    name         = "patient"
    image        = "${aws_ecr_repository.patient.repository_url}:bootstrap"
    essential    = true
    portMappings = [{ containerPort = 8000, protocol = "tcp" }]
    healthCheck = {
      command     = ["CMD-SHELL", "python -c \"import urllib.request; urllib.request.urlopen('http://localhost:8000/health')\" || exit 1"]
      interval    = 15
      timeout     = 5
      retries     = 3
      startPeriod = 20
    }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.patient.name
        awslogs-region        = var.region
        awslogs-stream-prefix = "patient"
      }
    }
  }])
}

resource "aws_ecs_service" "patient" {
  name            = "guarded-on-call-patient"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.patient.arn
  desired_count   = 0
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = data.aws_subnets.default.ids
    security_groups  = [aws_security_group.patient.id]
    assign_public_ip = true
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = false
  }

  lifecycle {
    ignore_changes = [task_definition, desired_count]
  }
}

resource "aws_cloudwatch_metric_alarm" "patient_memory_high" {
  alarm_name          = "guarded-patient-memory-high"
  namespace           = "AWS/ECS"
  metric_name         = "MemoryUtilization"
  statistic           = "Average"
  period              = 60
  evaluation_periods  = 2
  threshold           = 80
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  dimensions = {
    ClusterName = aws_ecs_cluster.main.name
    ServiceName = aws_ecs_service.patient.name
  }
}

resource "aws_cloudwatch_metric_alarm" "patient_cpu_high" {
  alarm_name          = "guarded-patient-cpu-high"
  namespace           = "AWS/ECS"
  metric_name         = "CPUUtilization"
  statistic           = "Average"
  period              = 60
  evaluation_periods  = 2
  threshold           = 80
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  dimensions = {
    ClusterName = aws_ecs_cluster.main.name
    ServiceName = aws_ecs_service.patient.name
  }
}

resource "aws_cloudwatch_log_metric_filter" "patient_errors" {
  name           = "patient-errors"
  log_group_name = aws_cloudwatch_log_group.patient.name
  pattern        = "?ERROR ?FATAL ?Traceback"

  metric_transformation {
    name      = "PatientErrors"
    namespace = "GuardedOnCall"
    value     = "1"
  }
}

resource "aws_cloudwatch_metric_alarm" "patient_errors" {
  alarm_name          = "guarded-patient-errors"
  namespace           = "GuardedOnCall"
  metric_name         = "PatientErrors"
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}

output "ecr_repository_url" {
  value = aws_ecr_repository.patient.repository_url
}

output "cluster_name" {
  value = aws_ecs_cluster.main.name
}

output "service_name" {
  value = aws_ecs_service.patient.name
}