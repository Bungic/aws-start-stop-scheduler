"""Optional SNS publish of the run summary. No topic set means silent."""
import json
import logging
from typing import Optional

import boto3

logger = logging.getLogger(__name__)


def publish_summary(topic_arn: Optional[str], action: str, summary: dict) -> None:
    if not topic_arn:
        return
    had_errors = bool(summary.get("errors"))
    status = "FAILED" if had_errors else "OK"
    subject = f"[{status}] start-stop-scheduler: {action}"
    # SNS subject is capped at 100 chars and forbids newlines.
    subject = subject[:100]
    try:
        boto3.client("sns").publish(
            TopicArn=topic_arn,
            Subject=subject,
            Message=json.dumps({"action": action, **summary}, indent=2),
        )
        logger.info("published summary to SNS topic")
    except Exception as exc:
        # Notification failure must not fail the whole run.
        logger.error("SNS publish failed: %s", exc)
