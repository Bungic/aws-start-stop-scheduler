# aws-start-stop-scheduler

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE) ![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white) ![AWS Lambda](https://img.shields.io/badge/AWS%20Lambda-FF9900?logo=awslambda&logoColor=white)

Two AWS Lambdas that start and stop tagged resources on a schedule, so dev and
test environments aren't billed around the clock. Tag what you want managed,
set a start cron and a stop cron, and the rest is automatic.

Covers EC2, RDS instances, RDS/Aurora/DocumentDB/Neptune clusters, ECS
services, and (optionally) EKS node groups and Karpenter. Everything past EC2
and RDS is opt-in, so a minimal deploy stays minimal.

## What it does

One codebase runs as two functions: a **starter** (`ACTION=start`) and a
**stopper** (`ACTION=stop`). An EventBridge schedule invokes each on its own
cron, in the timezone you choose.

On **stop**, for each enabled resource type, it finds resources carrying your
schedule tag and shuts them down: EC2 stopped, RDS/clusters stopped, ECS
services scaled to zero, EKS node group scaled down, Karpenter torn down. On
**start**, the reverse.

Each step is isolated. If stopping RDS fails, EC2 still stops, and the run
reports a partial result (HTTP 207) instead of throwing the whole thing away.

## Quick start (OpenTofu)

The `terraform/` directory provisions everything in one apply: both lambdas,
their IAM role, the SNS topic, the EventBridge schedules, the Function URLs,
and the optional Slack forwarder.

```bash
cd terraform
cp terraform.tfvars.example terraform.tfvars
# edit terraform.tfvars: region, crons, which features to enable

tofu init
tofu plan      # review what will be created
tofu apply
```

Then tag the resources you want managed:

```bash
aws ec2 create-tags --resources i-0123... --tags Key=Stopper,Value=yes
```

That's it. The stopper runs at your stop cron, the starter at your start cron.

> **Start with `dry_run = true`** (the example sets it). The lambdas will log
> and report exactly what they *would* stop without touching anything. Watch a
> cycle or two, confirm the right resources are matched, then set it to false.

## Tagging model

| Tag | Default | Meaning |
|---|---|---|
| schedule tag | `Stopper=yes` | This resource is managed by the scheduler. |
| protect tag | `DoNotStop=true` | Never stop this, even if it also has the schedule tag. |

The protect tag is the safety latch. Put it on anything that must never be
caught by a stop run (a shared bastion, a database someone's mid-migration on).
A resource with both tags is left running.

## Safety features

- **Dry-run** (`DRY_RUN=true`): every step logs and reports its intended action
  but makes no AWS mutation. The Slack message and the return value are marked
  as a dry-run.
- **Protection tag**: excluded from every stop and terminate set.
- **Verification** (`VERIFY_STATE=true`): after acting, poll EC2/RDS until they
  actually reach the target state, and report whether they got there in time.
- **Retry with backoff**: transient AWS errors (throttling, 5xx) are retried;
  permanent ones (bad params, access denied) fail immediately.

## Resource types

| Type | How start/stop works | Enable with |
|---|---|---|
| EC2 instances | `StartInstances` / `StopInstances` | `ENABLE_EC2` (default on) |
| RDS instances | `StartDBInstance` / `StopDBInstance` | `ENABLE_RDS` (default on) |
| Aurora clusters | `StartDBCluster` / `StopDBCluster` (rds client) | `ENABLE_AURORA` |
| DocumentDB | same cluster API, docdb client | `ENABLE_DOCDB` |
| Neptune | same cluster API, neptune client | `ENABLE_NEPTUNE` |
| ECS services | desiredCount 0 on stop, restored on start | `ENABLE_ECS` (+ `ECS_CLUSTER`) |
| EKS node group | `UpdateNodegroupConfig` scaling | `ENABLE_EKS_NODEGROUP` |
| Karpenter | scale deployment + delete NodeClaims + terminate nodes | `ENABLE_KARPENTER` |

**ECS detail:** services have no stop, only a desired count. On stop we record
the current count on the service's own tag (`scheduler:original-count`) and set
desiredCount to 0; on start we read that tag back and restore it. No external
state store needed.

**Karpenter** is the only feature that needs the `kubernetes` Python package
bundled. Leave it off and the package never loads, keeping the deployment
small. It also needs extra setup on the cluster side. See
[EKS and Karpenter](#eks-and-karpenter) below before enabling it.

## Notifications

If an SNS topic is configured, every run publishes a summary to it. The
included Slack forwarder lambda subscribes to that topic and posts a tidy
message: green for a clean run, red if any step failed, yellow for a dry-run.

The message reports counts only ("3 EC2 stopped, 1 RDS stopped"). It does not
estimate cost savings, because a per-instance guess (which ignores EBS storage
that keeps billing, reserved-instance coverage, and Spot vs On-Demand) would be
misleading. For real spend, use a Cost Explorer based report.

Set `slack_webhook_url` in the tfvars to enable it. Leave it empty and the
topic still exists (you can subscribe email or anything else to it).

## Security

**Function URL auth.** The Function URLs use `AWS_IAM` auth. There is no
application-level API key. Callers sign requests with SigV4 and AWS authorizes
them against the function's resource policy. A custom key checked from a query
string on a public (`NONE` auth) URL would leak into request logs and let
anyone holding the URL shut the environment down, so this avoids that pattern
entirely. In normal operation you don't call the URLs at all; the EventBridge
schedules invoke the lambdas directly.

**IAM least privilege.** The execution role allows only the API calls the code
makes. Writes are narrowed like this:

| Write | Narrowed by |
|---|---|
| EC2, RDS and cluster start/stop | the schedule tag (`aws:ResourceTag/Stopper = yes`) |
| Karpenter node termination | the Karpenter node tag and its value |
| ECS `UpdateService` | the schedule tag, inside the one ECS cluster |
| ECS `TagResource` / `UntagResource` | the schedule tag, and only the count tag key |
| EKS node group scaling | the ARN of the one node group (chosen by name, not by tag) |

So EC2, RDS, cluster and ECS resources without the schedule tag cannot be changed
by this role. The EKS node group is picked by its name and Karpenter nodes by
their own tag. The Kubernetes side of Karpenter is controlled by cluster RBAC,
not by IAM. The describe and list calls are read only and are not tag scoped.

DocumentDB and Neptune need no `docdb:` or `neptune-db:` rights: their cluster
APIs authorise as `rds:`.

The OpenTofu module creates statements only for the features you enable.
`iam-policy.json` is the reference policy for a manual setup with everything on:
replace `ECS_CLUSTER_NAME`, `EKS_CLUSTER_NAME`, `EKS_NODEGROUP_NAME` and the tag
values with yours, and delete the statements you do not need. Also change
`start-stop-scheduler-summary` if your SNS topic has another name (a wrong name
only logs an error and no summary arrives), and `scheduler:original-count` if you
set `ECS_COUNT_TAG_KEY`.

**Environment variables.** Lambda encrypts environment variables at rest by
default (AWS-managed KMS key). The scheduler's variables are non-secret config
(tag names, flags, the SNS topic ARN). The one value worth thinking about is
the Slack webhook URL on the forwarder: a webhook URL is effectively an
authorization token. For a hardening step, store it in AWS Secrets Manager and
have the forwarder read it at runtime, or attach a customer-managed KMS key to
the function. For a low-blast-radius notifier this is optional, but it's the
right move if your security baseline forbids tokens in environment variables.

**No secrets in the repo.** Everything environment-specific comes from tfvars
or env at deploy time. `terraform.tfvars` and `*.tfvars` are gitignored; only
`terraform.tfvars.example` (no real values) is committed.

## EKS and Karpenter

The EKS node group feature only uses the AWS API (`eks:UpdateNodegroupConfig`),
so it needs nothing special beyond the IAM permission. Karpenter is different:
the lambda has to reach inside the cluster and talk to the Kubernetes API, which
means it needs both extra setup and a clear understanding of what actually
happens. Read this section before turning `ENABLE_KARPENTER` on.

### How the lambda authenticates to the cluster

AWS IAM and Kubernetes RBAC are two separate authorization systems. Kubernetes
doesn't natively understand "IAM role". EKS bridges them: it maps an IAM
identity to a Kubernetes identity, then the cluster's normal RBAC decides what
that identity can do.

The lambda authenticates exactly the way `aws eks get-token` does:

1. It builds an STS `GetCallerIdentity` request (a harmless "who am I" call) and
   signs it with the lambda's own AWS credentials (SigV4), including the cluster
   name in an `x-k8s-aws-id` header so the token can't be replayed against a
   different cluster.
2. That signed URL, base64-url-encoded with a `k8s-aws-v1.` prefix, is the
   bearer token.
3. `eks:DescribeCluster` gives the API endpoint and the cluster CA certificate.
   The lambda builds a Kubernetes client from the endpoint, the CA, and the
   token.
4. EKS verifies the token by actually calling STS with that signed URL, confirms
   which IAM role it belongs to, and looks that role up in its identity map.

### Required cluster-side setup

This is the step people miss. The lambda's **execution role must be mapped to a
Kubernetes identity with enough RBAC permissions**, or the cluster returns 401 /
403 no matter how correct the code is.

- On clusters using the `aws-auth` ConfigMap (older default): add the lambda
  execution role ARN to `mapRoles` in the `aws-auth` ConfigMap in `kube-system`.
- On clusters using EKS Access Entries (newer): create an access entry for the
  lambda execution role ARN.

The mapped identity needs RBAC permission to:

- `patch` the Karpenter `Deployment` in the `karpenter` namespace (to scale it).
- `list` and `delete` `nodeclaims` in the `karpenter.sh` API group (the cluster
  scope). NodeClaims are a Karpenter Custom Resource, not a built-in object, so
  the RBAC role has to grant access to that custom resource explicitly.

A minimal cluster role binding for the mapped group covering those verbs on
`deployments` (apps group) and `nodeclaims` (karpenter.sh group) is enough.

### What stop actually does, and in what order

Order matters, because Karpenter fights back if you do it wrong. The stop path:

1. **Scale the Karpenter deployment to 0.** This stops the controller. If you
   skipped this and deleted nodes first, the still-running controller would just
   provision replacements while you're trying to shut down.
2. **Delete all NodeClaims.** A NodeClaim is Karpenter's custom object
   representing one provisioned node.
3. **Scale the EKS managed node group down.**
4. **Terminate leftover Karpenter EC2 nodes by tag** (AWS API).

### Does deleting a NodeClaim delete the node?

Only if the Karpenter controller is running. A NodeClaim has a finalizer, a
"run this cleanup before I'm actually deleted" hook, and Karpenter is what runs
it (drain the node, terminate the EC2 instance, then remove the NodeClaim).

But we scaled the controller to 0 in step 1, so there's nobody to run the
finalizer. The NodeClaim sits in `Terminating` and the real EC2 instance is not
freed. That's exactly why step 4 exists: it terminates the nodes directly
through the AWS API, by the `karpenter.k8s.aws/ec2nodeclass` tag Karpenter puts
on every node it provisions. Deleting the NodeClaims is the tidy intent;
terminating by tag is the guarantee.

If you would rather have Karpenter drain nodes gracefully, scale the controller
down *after* deleting NodeClaims instead of before. The tradeoff is a short
window where the controller may provision new nodes. This installer chooses the
hard, deterministic shutdown.

### What you must configure

| Variable | Required when Karpenter is on | Notes |
|---|---|---|
| `ENABLE_KARPENTER` | yes (`true`) | Also requires the kubernetes package bundled in the zip. |
| `EKS_CLUSTER_NAME` | yes | The lambda calls `DescribeCluster` on it. |
| `KARPENTER_NAMESPACE` | no (default `karpenter`) | Where the Karpenter deployment lives. |
| `KARPENTER_DEPLOYMENT` | no (default `karpenter`) | Deployment name to scale. |
| `KARPENTER_REPLICAS` | no (default `2`) | Scale-up target on start. |
| `KARPENTER_NODE_TAG_KEY` | no (default `karpenter.k8s.aws/ec2nodeclass`) | Tag used to find nodes to terminate. |
| `KARPENTER_NODE_TAG_VALUE` | yes if you want node termination | Empty value disables termination as a safety guard, so set it to your NodeClass name. |

### Bundling the kubernetes package

The default zip ships only the `.py` files. For Karpenter you must bundle the
`kubernetes` package into the deployment artifact:

```bash
pip install -r requirements.txt -t build/
cp *.py build/
# point the OpenTofu bundle_dir at build/, or zip build/ yourself
```

## Configuration reference

Set via environment variables (the OpenTofu module wires these from tfvars).

| Variable | Default | Notes |
|---|---|---|
| `ACTION` | (required) | `start` or `stop`. Set per lambda. |
| `DRY_RUN` | `false` | Report intended actions, change nothing. |
| `VERIFY_STATE` | `false` | Poll until resources reach the target state. |
| `VERIFY_TIMEOUT_SEC` | `120` | How long to wait while verifying. |
| `SCHEDULE_TAG_KEY` / `SCHEDULE_TAG_VALUE` | `Stopper` / `yes` | Resource selector. |
| `PROTECT_TAG_KEY` / `PROTECT_TAG_VALUE` | `DoNotStop` / `true` | Never-stop latch. |
| `ENABLE_EC2` / `ENABLE_RDS` | `true` | Core resource types. |
| `ENABLE_ECS` | `false` | Needs `ECS_CLUSTER`. |
| `ENABLE_AURORA` / `ENABLE_DOCDB` / `ENABLE_NEPTUNE` | `false` | Cluster types. |
| `ENABLE_EKS_NODEGROUP` | `false` | Needs `EKS_CLUSTER_NAME`, `EKS_NODEGROUP_NAME`. |
| `ENABLE_KARPENTER` | `false` | Needs `EKS_CLUSTER_NAME` + bundled kubernetes package. |
| `NODEGROUP_START_MIN` / `NODEGROUP_START_MAX` / `NODEGROUP_START_DESIRED` | `3` / `3` / `3` | Node group sizing applied on start. |
| `NODEGROUP_STOP_MIN` / `NODEGROUP_STOP_MAX` / `NODEGROUP_STOP_DESIRED` | `0` / `1` / `0` | Node group sizing applied on stop. |
| `KARPENTER_REPLICAS` | `2` | Scale-up target for the Karpenter deployment. |
| `KARPENTER_NAMESPACE` / `KARPENTER_DEPLOYMENT` | `karpenter` / `karpenter` | Where Karpenter runs. |
| `KARPENTER_NODE_TAG_KEY` / `KARPENTER_NODE_TAG_VALUE` | `karpenter.k8s.aws/ec2nodeclass` / (empty) | Tag for node termination; empty value disables it. |
| `ECS_COUNT_TAG_KEY` | `scheduler:original-count` | Tag where ECS desiredCount is saved. |
| `SNS_TOPIC_ARN` | (none) | Where run summaries are published. |
| `LOG_LEVEL` | `INFO` | Standard Python log levels. |

## Tests

Pure-logic paths are unit tested with boto3 and the Slack call mocked, so they
run with no AWS access:

```bash
pip install -r requirements-dev.txt
pytest tests/ slack_forwarder/tests/
```

## Caveats

- **Stopped Aurora auto-starts after 7 days.** This is an AWS limit, not
  something this tool controls. The scheduler will stop it again on the next
  stop run, but be aware a long weekend won't keep an Aurora cluster down
  indefinitely.
- **RDS and EBS still bill while stopped** (storage, provisioned IOPS, backups).
  The saving is on compute, not the whole bill.
- **ECS restore depends on the count tag.** If something strips the
  `scheduler:original-count` tag while a service is stopped, start can't know
  what to restore it to and skips it. Don't let other tooling clean that tag.

## Not included (and why)

- **Per-resource schedules** (each instance carrying its own hours in a tag).
  This version uses one global start cron and one stop cron. Per-resource
  schedules are a reasonable next step but a different shape of project.
- **DynamoDB state tracking / CloudWatch custom metrics.** ECS count is stored
  on the resource's own tag, so no external store is needed for the current
  scope. Metrics and a "don't start what I didn't stop" ledger are deliberately
  out of scope here.
- **Cost estimates.** See the Notifications section.

## Files

| Path | What it is |
|---|---|
| `lambda_function.py` | Entry point + start/stop orchestration |
| `config.py` | Env loading, validation, feature flags |
| `aws_resources.py` | EC2/RDS/cluster/ECS/EKS operations, retry, dry-run |
| `eks_karpenter.py` | Kubernetes/Karpenter ops (lazy-imported) |
| `notifications.py` | SNS publish |
| `slack_forwarder/` | Separate lambda: SNS to Slack |
| `terraform/` | OpenTofu module for the whole stack |
| `iam-policy.json` | Reference least-privilege policy |
| `tests/` | Unit tests |

## License

MIT. See [LICENSE](LICENSE).

---

Part of my cloud-engineering portfolio → **[frkangungor.com](https://frkangungor.com)**
