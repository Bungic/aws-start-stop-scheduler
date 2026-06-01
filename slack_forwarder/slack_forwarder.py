"""SNS -> Slack forwarder. Turns each run summary into a colored Slack post:
green clean, red on failure, yellow on dry-run. Counts only, no cost estimate.
urllib3 is already in the Lambda runtime, so nothing extra to package.
"""
import json
import logging
import os
import urllib3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

http = urllib3.PoolManager()

GREEN = "#36a64f"
RED = "#e01e5a"
YELLOW = "#dbab09"

# Summary keys we render as "label: value" when present and non-zero.
_COUNT_FIELDS = [
    ("ec2_started", "EC2 started"),
    ("ec2_stopped", "EC2 stopped"),
    ("rds_started", "RDS started"),
    ("rds_stopped", "RDS stopped"),
    ("aurora_started", "Aurora started"),
    ("aurora_stopped", "Aurora stopped"),
    ("docdb_started", "DocumentDB started"),
    ("docdb_stopped", "DocumentDB stopped"),
    ("neptune_started", "Neptune started"),
    ("neptune_stopped", "Neptune stopped"),
    ("ecs_started", "ECS services started"),
    ("ecs_stopped", "ECS services stopped"),
    ("karpenter_nodes_terminated", "Karpenter nodes terminated"),
    ("nodeclaims_deleted", "NodeClaims deleted"),
]


def _color(summary: dict) -> str:
    if summary.get("errors"):
        return RED
    if summary.get("dry_run"):
        return YELLOW
    return GREEN


def build_slack_message(action: str, summary: dict) -> dict:
    dry = summary.get("dry_run")
    errors = summary.get("errors") or []

    if errors:
        headline = f":x: start-stop-scheduler: *{action}* completed with {len(errors)} error(s)"
    elif dry:
        headline = f":mag: start-stop-scheduler: *{action}* DRY-RUN (no changes made)"
    else:
        headline = f":white_check_mark: start-stop-scheduler: *{action}* completed"

    lines = [f"*{label}:* {summary[key]}"
             for key, label in _COUNT_FIELDS
             if summary.get(key)]
    if "nodegroup_scaled_to" in summary:
        lines.append(f"*EKS node group scaled to:* {summary['nodegroup_scaled_to']}")
    if "karpenter_scaled_to" in summary:
        lines.append(f"*Karpenter scaled to:* {summary['karpenter_scaled_to']}")

    body = "\n".join(lines) if lines else "_No resources matched._"
    if errors:
        body += "\n\n*Errors:*\n" + "\n".join(f"- {e}" for e in errors)

    # Slack renders the top-level "text" once, above the attachment. The colored
    # attachment carries only the body; repeating the headline there would make
    # Slack show it twice.
    return {
        "text": headline,
        "attachments": [{
            "color": _color(summary),
            "blocks": [
                {"type": "section", "text": {"type": "mrkdwn", "text": body}},
            ],
        }],
    }


def post_to_slack(webhook_url: str, message: dict) -> int:
    resp = http.request(
        "POST", webhook_url,
        body=json.dumps(message).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    return resp.status


def lambda_handler(event, context):  # noqa: ARG001 - Lambda signature
    webhook = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
    if not webhook:
        raise RuntimeError("SLACK_WEBHOOK_URL is required but not set.")

    for record in event.get("Records", []):
        raw = record.get("Sns", {}).get("Message", "{}")
        try:
            summary = json.loads(raw)
        except json.JSONDecodeError:
            logger.error("could not parse SNS message: %s", raw[:200])
            continue
        action = summary.pop("action", "run")
        message = build_slack_message(action, summary)
        status = post_to_slack(webhook, message)
        # 2xx is success; anything else we log and let SNS retry the delivery.
        if status >= 300:
            logger.error("slack webhook returned %d", status)
        else:
            logger.info("posted %s summary to slack", action)

    return {"statusCode": 200}
