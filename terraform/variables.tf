variable "region" {
  description = "AWS region to deploy into."
  type        = string
  default     = "eu-west-1"
}

variable "name_prefix" {
  description = "Prefix for created resource names."
  type        = string
  default     = "start-stop-scheduler"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,32}$", var.name_prefix))
    error_message = "name_prefix must be lowercase letters, digits, and hyphens, starting with a letter (max 33 chars)."
  }
}

# --- schedule ---------------------------------------------------------------

variable "start_cron" {
  description = "EventBridge Scheduler cron for starting resources, 6 fields, no 'cron()' wrapper."
  type        = string
  default     = "0 8 ? * MON-FRI *" # 08:00 on weekdays

  validation {
    condition     = length(split(" ", var.start_cron)) == 6
    error_message = "start_cron must be a 6-field EventBridge cron expression (without the cron() wrapper)."
  }
}

variable "stop_cron" {
  description = "EventBridge Scheduler cron for stopping resources, 6 fields, no 'cron()' wrapper."
  type        = string
  default     = "0 20 ? * MON-FRI *" # 20:00 on weekdays

  validation {
    condition     = length(split(" ", var.stop_cron)) == 6
    error_message = "stop_cron must be a 6-field EventBridge cron expression (without the cron() wrapper)."
  }
}

variable "schedule_timezone" {
  description = "IANA timezone for the schedules (EventBridge Scheduler is timezone-aware)."
  type        = string
  default     = "Europe/Istanbul"
}

# --- resource selection -----------------------------------------------------

variable "schedule_tag_key" {
  type    = string
  default = "Stopper"
}

variable "schedule_tag_value" {
  type    = string
  default = "yes"
}

variable "protect_tag_key" {
  type    = string
  default = "DoNotStop"
}

variable "protect_tag_value" {
  type    = string
  default = "true"
}

# --- feature toggles --------------------------------------------------------

variable "enable_ec2" {
  type    = bool
  default = true
}

variable "enable_rds" {
  type    = bool
  default = true
}

variable "enable_ecs" {
  type    = bool
  default = false
}

variable "enable_aurora" {
  type    = bool
  default = false
}

variable "enable_docdb" {
  type    = bool
  default = false
}

variable "enable_neptune" {
  type    = bool
  default = false
}

variable "enable_eks_nodegroup" {
  type    = bool
  default = false
}

variable "enable_karpenter" {
  type    = bool
  default = false
}

variable "dry_run" {
  description = "When true, the lambdas report intended actions without mutating AWS."
  type        = bool
  default     = false
}

variable "verify_state" {
  description = "Poll resource state after acting to confirm the change."
  type        = bool
  default     = false
}

variable "verify_timeout_sec" {
  description = "How long to poll while verifying resource state."
  type        = number
  default     = 120
}

variable "log_level" {
  description = "Python log level for the lambdas (INFO, DEBUG, WARNING, ...)."
  type        = string
  default     = "INFO"
}

# --- resource identifiers (needed only for the features you enable) ---------

variable "ecs_cluster" {
  type    = string
  default = ""
}

variable "ecs_count_tag_key" {
  description = "Tag key where an ECS service's desiredCount is saved across a stop/start."
  type        = string
  default     = "scheduler:original-count"
}

variable "eks_cluster_name" {
  type    = string
  default = ""
}

variable "eks_nodegroup_name" {
  type    = string
  default = ""
}

# --- EKS node group sizing (only used when enable_eks_nodegroup = true) ------

variable "nodegroup_start_min" {
  type    = number
  default = 3
}
variable "nodegroup_start_max" {
  type    = number
  default = 3
}
variable "nodegroup_start_desired" {
  type    = number
  default = 3
}
variable "nodegroup_stop_min" {
  type    = number
  default = 0
}
variable "nodegroup_stop_max" {
  type    = number
  default = 1
}
variable "nodegroup_stop_desired" {
  type    = number
  default = 0
}

# --- karpenter (only used when enable_karpenter = true) ---------------------

variable "karpenter_namespace" {
  description = "Namespace where the Karpenter deployment runs."
  type        = string
  default     = "karpenter"
}

variable "karpenter_deployment" {
  description = "Name of the Karpenter deployment to scale."
  type        = string
  default     = "karpenter"
}

variable "karpenter_replicas" {
  description = "Replica count Karpenter is scaled back up to on start."
  type        = number
  default     = 2
}

variable "karpenter_node_tag_key" {
  description = "EC2 tag key Karpenter puts on nodes it provisions; used to find them for termination."
  type        = string
  default     = "karpenter.k8s.aws/ec2nodeclass"
}

variable "karpenter_node_tag_value" {
  description = "Value for karpenter_node_tag_key (your NodeClass name). Empty disables node termination as a safety guard."
  type        = string
  default     = ""
}

# --- notifications ----------------------------------------------------------

variable "slack_webhook_url" {
  description = "Slack incoming webhook URL. Leave empty to skip the Slack forwarder."
  type        = string
  default     = ""
  sensitive   = true

  validation {
    condition     = var.slack_webhook_url == "" || startswith(var.slack_webhook_url, "https://hooks.slack.com/")
    error_message = "slack_webhook_url must be empty or a https://hooks.slack.com/ URL."
  }
}

variable "notification_email" {
  description = "Optional email subscribed to the SNS topic (in addition to Slack)."
  type        = string
  default     = ""
}

# --- packaging --------------------------------------------------------------

variable "bundle_dir" {
  description = "Directory containing the scheduler code to zip. Run the build step in the README first if Karpenter is enabled (it needs the kubernetes package bundled)."
  type        = string
  default     = "../"
}
