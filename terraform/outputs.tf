output "starter_function_url" {
  description = "IAM-auth Function URL for the starter (SigV4 required to invoke)."
  value       = aws_lambda_function_url.starter.function_url
}

output "stopper_function_url" {
  description = "IAM-auth Function URL for the stopper."
  value       = aws_lambda_function_url.stopper.function_url
}

output "sns_topic_arn" {
  value = aws_sns_topic.summary.arn
}

output "start_schedule" {
  value = "${aws_scheduler_schedule.start.schedule_expression} (${var.schedule_timezone})"
}

output "stop_schedule" {
  value = "${aws_scheduler_schedule.stop.schedule_expression} (${var.schedule_timezone})"
}
