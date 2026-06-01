"""Tests for the SNS -> Slack forwarder."""
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

# Make slack_forwarder.py importable.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import slack_forwarder as sf


def test_color_green_on_clean_run():
    assert sf._color({"errors": []}) == sf.GREEN


def test_color_red_on_errors():
    assert sf._color({"errors": ["x"]}) == sf.RED


def test_color_yellow_on_dry_run():
    assert sf._color({"errors": [], "dry_run": True}) == sf.YELLOW


def test_errors_take_priority_over_dry_run():
    # a dry-run that still errored should be red, not yellow
    assert sf._color({"errors": ["x"], "dry_run": True}) == sf.RED


def test_message_success():
    msg = sf.build_slack_message("stop", {
        "dry_run": False, "errors": [], "ec2_stopped": 2, "rds_stopped": 1,
    })
    assert ":white_check_mark:" in msg["text"]
    assert msg["attachments"][0]["color"] == sf.GREEN
    body = msg["attachments"][0]["blocks"][0]["text"]["text"]
    assert "EC2 stopped:* 2" in body
    assert "RDS stopped:* 1" in body


def test_message_dry_run():
    msg = sf.build_slack_message("stop", {
        "dry_run": True, "errors": [], "ec2_stopped": 5,
    })
    assert "DRY-RUN" in msg["text"]
    assert msg["attachments"][0]["color"] == sf.YELLOW


def test_message_errors_listed():
    msg = sf.build_slack_message("start", {
        "dry_run": False, "errors": ["ec2_start: boom", "rds_start: nope"],
        "rds_started": 1,
    })
    assert ":x:" in msg["text"]
    assert msg["attachments"][0]["color"] == sf.RED
    body = msg["attachments"][0]["blocks"][0]["text"]["text"]
    assert "ec2_start: boom" in body
    assert "rds_start: nope" in body


def test_message_no_resources():
    msg = sf.build_slack_message("start", {"dry_run": False, "errors": []})
    body = msg["attachments"][0]["blocks"][0]["text"]["text"]
    assert "No resources matched" in body


def test_zero_counts_omitted():
    msg = sf.build_slack_message("stop", {
        "dry_run": False, "errors": [], "ec2_stopped": 0, "rds_stopped": 3,
    })
    body = msg["attachments"][0]["blocks"][0]["text"]["text"]
    assert "EC2 stopped" not in body  # zero -> omitted
    assert "RDS stopped:* 3" in body


def test_handler_posts_each_record(monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.test/x")
    posted = []
    monkeypatch.setattr(sf, "post_to_slack", lambda url, msg: posted.append((url, msg)) or 200)
    event = {"Records": [
        {"Sns": {"Message": json.dumps({"action": "stop", "errors": [], "ec2_stopped": 1})}},
    ]}
    sf.lambda_handler(event, None)
    assert len(posted) == 1
    assert posted[0][0] == "https://hooks.slack.test/x"


def test_handler_requires_webhook(monkeypatch):
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    import pytest
    with pytest.raises(RuntimeError, match="SLACK_WEBHOOK_URL"):
        sf.lambda_handler({"Records": []}, None)
