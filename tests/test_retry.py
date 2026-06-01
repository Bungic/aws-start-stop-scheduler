"""Tests for the with_retry transient-error helper."""
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

import aws_resources as aws


def _client_error(code):
    return ClientError({"Error": {"Code": code, "Message": code}}, "Op")


def test_succeeds_first_try():
    fn = MagicMock(return_value="ok")
    assert aws.with_retry(fn) == "ok"
    assert fn.call_count == 1


def test_retries_on_throttling(monkeypatch):
    monkeypatch.setattr(aws.time, "sleep", lambda _: None)
    fn = MagicMock(side_effect=[_client_error("Throttling"), "ok"])
    assert aws.with_retry(fn, attempts=3, base_delay=0.01) == "ok"
    assert fn.call_count == 2


def test_gives_up_after_attempts(monkeypatch):
    monkeypatch.setattr(aws.time, "sleep", lambda _: None)
    fn = MagicMock(side_effect=_client_error("ThrottlingException"))
    with pytest.raises(ClientError):
        aws.with_retry(fn, attempts=3, base_delay=0.01)
    assert fn.call_count == 3


def test_does_not_retry_permanent_error():
    fn = MagicMock(side_effect=_client_error("AccessDenied"))
    with pytest.raises(ClientError):
        aws.with_retry(fn, attempts=4)
    assert fn.call_count == 1  # raised immediately, no retry
