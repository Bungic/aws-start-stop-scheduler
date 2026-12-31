# Changelog

## Unreleased

- IAM: removed `neptune-db:*` and `docdb:DescribeDBClusters`. Neptune and DocumentDB cluster calls authorise as `rds:`.
- IAM: ECS writes now need the schedule tag and are limited to the one cluster; tag writes are limited to the count tag.
- IAM: EKS rights are limited to the named cluster and node group; `sns:Publish` to the summary topic.
- OpenTofu: policy statements are created only for enabled features.
- Tests: the reference policy is checked against the calls in the code.

## 1.0.0 - 2026-06-01

First release. Two scheduler lambdas that start and stop tagged AWS resources
on a cron, with optional EKS node group and Karpenter support.

What it does:

- Two lambdas from one codebase: starter (`ACTION=start`) and stopper
  (`ACTION=stop`), invoked by EventBridge schedules on separate crons with a
  configurable timezone.
- Manages EC2 instances, RDS instances, Aurora/DocumentDB/Neptune clusters, ECS
  services, EKS managed node groups, and Karpenter. Everything past EC2/RDS is
  opt-in via env flags.
- Each step is isolated; a partial failure returns HTTP 207 with a per-step
  summary instead of aborting the run.

Safety:

- Dry-run mode: report intended actions, mutate nothing.
- Protection tag (`DoNotStop=true`): excluded from every stop/terminate set.
- State verification: poll EC2/RDS until they reach the target state.
- Retry with exponential backoff on transient AWS errors; immediate failure on
  permanent ones.

Security:

- Function URLs use `AWS_IAM` auth (SigV4), so there is no application-level API
  key to leak.
- Start/stop/terminate IAM actions are scoped with a resource tag condition.
- Everything configurable is an environment variable; nothing customer-specific
  is baked into the code.

Resource-type details:

- ECS services store their pre-stop desiredCount on their own tag
  (`scheduler:original-count`) and restore from it, so no external state store
  is required.
- Aurora/DocumentDB/Neptune share one cluster code path, differing only by
  boto3 client.
- Karpenter support is lazy-imported, so the `kubernetes` package is only loaded
  when that feature is enabled.

Notifications:

- Optional SNS summary per run.
- A separate Slack forwarder lambda turns SNS messages into colored Slack posts
  (green/red/yellow). Counts only, no cost estimate (a guess would mislead;
  real spend belongs to a Cost Explorer report).

Deployment:

- OpenTofu module under `terraform/` provisions both lambdas, IAM, SNS,
  EventBridge schedules, Function URLs, and the optional Slack forwarder in one
  apply.

Testing:

- 47 unit tests across config, orchestration, AWS-resource logic, and the Slack
  forwarder. boto3 and the Slack webhook are mocked; tests run without AWS.

Known limits (documented in the README):

- Stopped Aurora clusters auto-start after 7 days (an AWS limit).
- RDS/EBS storage keeps billing while compute is stopped.
- ECS restore depends on the count tag staying intact.
