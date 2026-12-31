data "aws_caller_identity" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  slack_on   = var.slack_webhook_url != ""

  clusters_on = var.enable_aurora || var.enable_docdb || var.enable_neptune

  # ecs_cluster may be a name or an ARN; IAM needs the name inside the ARNs.
  ecs_cluster_name = element(reverse(split("/", var.ecs_cluster)), 0)
  ecs_cluster_arn  = "arn:aws:ecs:${var.region}:${local.account_id}:cluster/${local.ecs_cluster_name}"
  ecs_service_arns = "arn:aws:ecs:${var.region}:${local.account_id}:service/${local.ecs_cluster_name}/*"

  # Environment shared by both scheduler lambdas. The per-lambda ACTION is
  # merged in below.
  common_env = {
    DRY_RUN              = tostring(var.dry_run)
    VERIFY_STATE         = tostring(var.verify_state)
    VERIFY_TIMEOUT_SEC   = tostring(var.verify_timeout_sec)
    SCHEDULE_TAG_KEY     = var.schedule_tag_key
    SCHEDULE_TAG_VALUE   = var.schedule_tag_value
    PROTECT_TAG_KEY      = var.protect_tag_key
    PROTECT_TAG_VALUE    = var.protect_tag_value
    ENABLE_EC2           = tostring(var.enable_ec2)
    ENABLE_RDS           = tostring(var.enable_rds)
    ENABLE_ECS           = tostring(var.enable_ecs)
    ENABLE_AURORA        = tostring(var.enable_aurora)
    ENABLE_DOCDB         = tostring(var.enable_docdb)
    ENABLE_NEPTUNE       = tostring(var.enable_neptune)
    ENABLE_EKS_NODEGROUP = tostring(var.enable_eks_nodegroup)
    ENABLE_KARPENTER     = tostring(var.enable_karpenter)
    ECS_CLUSTER          = var.ecs_cluster
    ECS_COUNT_TAG_KEY    = var.ecs_count_tag_key
    EKS_CLUSTER_NAME     = var.eks_cluster_name
    EKS_NODEGROUP_NAME   = var.eks_nodegroup_name

    NODEGROUP_START_MIN     = tostring(var.nodegroup_start_min)
    NODEGROUP_START_MAX     = tostring(var.nodegroup_start_max)
    NODEGROUP_START_DESIRED = tostring(var.nodegroup_start_desired)
    NODEGROUP_STOP_MIN      = tostring(var.nodegroup_stop_min)
    NODEGROUP_STOP_MAX      = tostring(var.nodegroup_stop_max)
    NODEGROUP_STOP_DESIRED  = tostring(var.nodegroup_stop_desired)

    KARPENTER_NAMESPACE      = var.karpenter_namespace
    KARPENTER_DEPLOYMENT     = var.karpenter_deployment
    KARPENTER_REPLICAS       = tostring(var.karpenter_replicas)
    KARPENTER_NODE_TAG_KEY   = var.karpenter_node_tag_key
    KARPENTER_NODE_TAG_VALUE = var.karpenter_node_tag_value

    SNS_TOPIC_ARN = aws_sns_topic.summary.arn
    LOG_LEVEL     = var.log_level
  }
}

# ---------------------------------------------------------------------------
# Packaging: zip the scheduler code (excludes terraform/, tests/, forwarder).
# ---------------------------------------------------------------------------
data "archive_file" "scheduler" {
  type        = "zip"
  source_dir  = var.bundle_dir
  output_path = "${path.module}/.build/scheduler.zip"
  excludes = [
    "terraform", "tests", "slack_forwarder", ".git", ".pytest_cache",
    "__pycache__", "requirements-dev.txt", "README.md", "CHANGELOG.md",
  ]
}

data "archive_file" "forwarder" {
  type        = "zip"
  source_dir  = "${var.bundle_dir}/slack_forwarder"
  output_path = "${path.module}/.build/forwarder.zip"
  excludes    = ["tests", "__pycache__"]
}

# ---------------------------------------------------------------------------
# SNS topic for run summaries.
# ---------------------------------------------------------------------------
resource "aws_sns_topic" "summary" {
  name = "${var.name_prefix}-summary"
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.notification_email != "" ? 1 : 0
  topic_arn = aws_sns_topic.summary.arn
  protocol  = "email"
  endpoint  = var.notification_email
}

# ---------------------------------------------------------------------------
# IAM role + least-privilege policy for the scheduler lambdas.
# ---------------------------------------------------------------------------
data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "scheduler" {
  name               = "${var.name_prefix}-role"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "scheduler" {
  dynamic "statement" {
    for_each = var.enable_ec2 || var.enable_karpenter ? [1] : []
    content {
      sid       = "DiscoverEC2"
      actions   = ["ec2:DescribeInstances"]
      resources = ["*"]
    }
  }
  dynamic "statement" {
    for_each = var.enable_rds ? [1] : []
    content {
      sid       = "DiscoverRDS"
      actions   = ["rds:DescribeDBInstances", "rds:ListTagsForResource"]
      resources = ["*"]
    }
  }
  dynamic "statement" {
    for_each = local.clusters_on ? [1] : []
    content {
      sid       = "DiscoverClusters"
      actions   = ["rds:DescribeDBClusters", "rds:ListTagsForResource"]
      resources = ["*"]
    }
  }
  dynamic "statement" {
    for_each = var.enable_ec2 ? [1] : []
    content {
      sid       = "StartStopEC2"
      actions   = ["ec2:StartInstances", "ec2:StopInstances"]
      resources = ["*"]
      condition {
        test     = "StringEquals"
        variable = "aws:ResourceTag/${var.schedule_tag_key}"
        values   = [var.schedule_tag_value]
      }
    }
  }
  dynamic "statement" {
    for_each = var.enable_rds ? [1] : []
    content {
      sid       = "StartStopRDS"
      actions   = ["rds:StartDBInstance", "rds:StopDBInstance"]
      resources = ["*"]
      condition {
        test     = "StringEquals"
        variable = "aws:ResourceTag/${var.schedule_tag_key}"
        values   = [var.schedule_tag_value]
      }
    }
  }
  dynamic "statement" {
    for_each = local.clusters_on ? [1] : []
    content {
      sid       = "StartStopClusters"
      actions   = ["rds:StartDBCluster", "rds:StopDBCluster"]
      resources = ["*"]
      condition {
        test     = "StringEquals"
        variable = "aws:ResourceTag/${var.schedule_tag_key}"
        values   = [var.schedule_tag_value]
      }
    }
  }
  dynamic "statement" {
    for_each = var.enable_ecs ? [1] : []
    content {
      sid       = "ECSListServices"
      actions   = ["ecs:ListServices"]
      resources = ["*"]
      condition {
        test     = "ArnEquals"
        variable = "ecs:cluster"
        values   = [local.ecs_cluster_arn]
      }
    }
  }
  dynamic "statement" {
    for_each = var.enable_ecs ? [1] : []
    content {
      sid       = "ECSDescribeServices"
      actions   = ["ecs:DescribeServices"]
      resources = [local.ecs_service_arns]
    }
  }
  dynamic "statement" {
    for_each = var.enable_ecs ? [1] : []
    content {
      sid       = "ECSScaleTaggedServices"
      actions   = ["ecs:UpdateService"]
      resources = [local.ecs_service_arns]
      condition {
        test     = "StringEquals"
        variable = "aws:ResourceTag/${var.schedule_tag_key}"
        values   = [var.schedule_tag_value]
      }
    }
  }
  dynamic "statement" {
    for_each = var.enable_ecs ? [1] : []
    content {
      sid       = "ECSCountTagOnTaggedServices"
      actions   = ["ecs:TagResource", "ecs:UntagResource"]
      resources = [local.ecs_service_arns]
      condition {
        test     = "StringEquals"
        variable = "aws:ResourceTag/${var.schedule_tag_key}"
        values   = [var.schedule_tag_value]
      }
      condition {
        test     = "ForAllValues:StringEquals"
        variable = "aws:TagKeys"
        values   = [var.ecs_count_tag_key]
      }
    }
  }
  dynamic "statement" {
    for_each = var.enable_karpenter ? [1] : []
    content {
      sid       = "EKSDescribeCluster"
      actions   = ["eks:DescribeCluster"]
      resources = ["arn:aws:eks:${var.region}:${local.account_id}:cluster/${var.eks_cluster_name}"]
    }
  }
  dynamic "statement" {
    for_each = var.enable_eks_nodegroup ? [1] : []
    content {
      sid       = "EKSScaleNodeGroup"
      actions   = ["eks:UpdateNodegroupConfig"]
      resources = ["arn:aws:eks:${var.region}:${local.account_id}:nodegroup/${var.eks_cluster_name}/${var.eks_nodegroup_name}/*"]
    }
  }
  dynamic "statement" {
    for_each = var.enable_karpenter ? [1] : []
    content {
      sid       = "TerminateKarpenter"
      actions   = ["ec2:TerminateInstances"]
      resources = ["*"]
      condition {
        test     = "StringEquals"
        variable = "aws:ResourceTag/${var.karpenter_node_tag_key}"
        values   = [var.karpenter_node_tag_value]
      }
    }
  }
  statement {
    sid       = "PublishSNS"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.summary.arn]
  }
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["arn:aws:logs:*:*:*"]
  }
}

resource "aws_iam_role_policy" "scheduler" {
  name   = "${var.name_prefix}-inline"
  role   = aws_iam_role.scheduler.id
  policy = data.aws_iam_policy_document.scheduler.json
}

# ---------------------------------------------------------------------------
# The two scheduler lambdas: starter (ACTION=start) and stopper (ACTION=stop).
# ---------------------------------------------------------------------------
resource "aws_lambda_function" "starter" {
  function_name    = "${var.name_prefix}-starter"
  role             = aws_iam_role.scheduler.arn
  runtime          = "python3.12"
  handler          = "lambda_function.lambda_handler"
  filename         = data.archive_file.scheduler.output_path
  source_code_hash = data.archive_file.scheduler.output_base64sha256
  timeout          = 300
  memory_size      = 256
  environment {
    variables = merge(local.common_env, { ACTION = "start" })
  }
}

resource "aws_lambda_function" "stopper" {
  function_name    = "${var.name_prefix}-stopper"
  role             = aws_iam_role.scheduler.arn
  runtime          = "python3.12"
  handler          = "lambda_function.lambda_handler"
  filename         = data.archive_file.scheduler.output_path
  source_code_hash = data.archive_file.scheduler.output_base64sha256
  timeout          = 300
  memory_size      = 256
  environment {
    variables = merge(local.common_env, { ACTION = "stop" })
  }
}

# Function URLs with IAM auth (no public access, no application API key).
resource "aws_lambda_function_url" "starter" {
  function_name      = aws_lambda_function.starter.function_name
  authorization_type = "AWS_IAM"
}

resource "aws_lambda_function_url" "stopper" {
  function_name      = aws_lambda_function.stopper.function_name
  authorization_type = "AWS_IAM"
}

# ---------------------------------------------------------------------------
# Slack forwarder lambda (only when a webhook is provided).
# ---------------------------------------------------------------------------
resource "aws_iam_role" "forwarder" {
  count              = local.slack_on ? 1 : 0
  name               = "${var.name_prefix}-forwarder-role"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

resource "aws_iam_role_policy" "forwarder_logs" {
  count = local.slack_on ? 1 : 0
  name  = "${var.name_prefix}-forwarder-logs"
  role  = aws_iam_role.forwarder[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = "arn:aws:logs:*:*:*"
    }]
  })
}

resource "aws_lambda_function" "forwarder" {
  count            = local.slack_on ? 1 : 0
  function_name    = "${var.name_prefix}-slack-forwarder"
  role             = aws_iam_role.forwarder[0].arn
  runtime          = "python3.12"
  handler          = "slack_forwarder.lambda_handler"
  filename         = data.archive_file.forwarder.output_path
  source_code_hash = data.archive_file.forwarder.output_base64sha256
  timeout          = 30
  memory_size      = 128
  environment {
    variables = { SLACK_WEBHOOK_URL = var.slack_webhook_url }
  }
}

resource "aws_sns_topic_subscription" "slack" {
  count     = local.slack_on ? 1 : 0
  topic_arn = aws_sns_topic.summary.arn
  protocol  = "lambda"
  endpoint  = aws_lambda_function.forwarder[0].arn
}

resource "aws_lambda_permission" "sns_invoke_forwarder" {
  count         = local.slack_on ? 1 : 0
  statement_id  = "AllowSNSInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.forwarder[0].function_name
  principal     = "sns.amazonaws.com"
  source_arn    = aws_sns_topic.summary.arn
}

# ---------------------------------------------------------------------------
# EventBridge Scheduler: cron triggers that invoke the lambdas directly.
# ---------------------------------------------------------------------------
data "aws_iam_policy_document" "scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "eventbridge" {
  name               = "${var.name_prefix}-eventbridge-role"
  assume_role_policy = data.aws_iam_policy_document.scheduler_assume.json
}

resource "aws_iam_role_policy" "eventbridge_invoke" {
  name = "${var.name_prefix}-eventbridge-invoke"
  role = aws_iam_role.eventbridge.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "lambda:InvokeFunction"
      Resource = [aws_lambda_function.starter.arn, aws_lambda_function.stopper.arn]
    }]
  })
}

resource "aws_scheduler_schedule" "start" {
  name                         = "${var.name_prefix}-start"
  schedule_expression          = "cron(${var.start_cron})"
  schedule_expression_timezone = var.schedule_timezone
  flexible_time_window {
    mode = "OFF"
  }
  target {
    arn      = aws_lambda_function.starter.arn
    role_arn = aws_iam_role.eventbridge.arn
  }
}

resource "aws_scheduler_schedule" "stop" {
  name                         = "${var.name_prefix}-stop"
  schedule_expression          = "cron(${var.stop_cron})"
  schedule_expression_timezone = var.schedule_timezone
  flexible_time_window {
    mode = "OFF"
  }
  target {
    arn      = aws_lambda_function.stopper.arn
    role_arn = aws_iam_role.eventbridge.arn
  }
}
