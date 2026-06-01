"""Tests for the orchestration in lambda_function, with aws_resources mocked."""
import json
from unittest.mock import MagicMock

import pytest

import aws_resources
import lambda_function as lf
from config import Config


def make_cfg(**overrides) -> Config:
    base = dict(
        action="start",
        dry_run=False,
        verify=False, verify_timeout_sec=120,
        tag_key="Stopper", tag_value="yes",
        protect_tag_key="DoNotStop", protect_tag_value="true",
        enable_ec2=True, enable_rds=True, enable_ecs=False,
        enable_aurora=False, enable_docdb=False, enable_neptune=False,
        ecs_cluster="", ecs_count_tag_key="scheduler:original-count",
        enable_eks_nodegroup=False,
        eks_cluster_name="", eks_nodegroup_name="",
        nodegroup_min=3, nodegroup_max=3, nodegroup_desired=3,
        nodegroup_stop_min=0, nodegroup_stop_max=1, nodegroup_stop_desired=0,
        enable_karpenter=False,
        karpenter_namespace="karpenter", karpenter_deployment="karpenter",
        karpenter_replicas=2,
        karpenter_node_tag_key="karpenter.k8s.aws/ec2nodeclass",
        karpenter_node_tag_value="node-provider",
        sns_topic_arn=None, log_level="INFO",
    )
    base.update(overrides)
    return Config(**base)


@pytest.fixture(autouse=True)
def mock_aws(monkeypatch):
    monkeypatch.setattr(aws_resources, "start_ec2", MagicMock(return_value=2))
    monkeypatch.setattr(aws_resources, "stop_ec2", MagicMock(return_value=2))
    monkeypatch.setattr(aws_resources, "start_rds", MagicMock(return_value=1))
    monkeypatch.setattr(aws_resources, "stop_rds", MagicMock(return_value=1))
    monkeypatch.setattr(aws_resources, "scale_nodegroup", MagicMock())
    monkeypatch.setattr(aws_resources, "terminate_ec2_by_tag", MagicMock(return_value=4))
    monkeypatch.setattr(aws_resources, "start_clusters", MagicMock(return_value=1))
    monkeypatch.setattr(aws_resources, "stop_clusters", MagicMock(return_value=1))
    monkeypatch.setattr(aws_resources, "start_ecs_services", MagicMock(return_value=2))
    monkeypatch.setattr(aws_resources, "stop_ecs_services", MagicMock(return_value=2))
    monkeypatch.setattr(aws_resources, "cluster_client", MagicMock(return_value="client"))
    monkeypatch.setattr(aws_resources, "wait_for_ec2_state", MagicMock(return_value=True))
    monkeypatch.setattr(aws_resources, "wait_for_rds_state", MagicMock(return_value=True))
    monkeypatch.setattr(aws_resources, "find_ec2_by_tag", MagicMock(return_value=["i-1"]))
    monkeypatch.setattr(aws_resources, "find_rds_by_tag", MagicMock(return_value=["db-1"]))


def test_plain_start_counts():
    summary = lf.run(make_cfg(action="start"))
    assert summary["ec2_started"] == 2
    assert summary["rds_started"] == 1
    assert summary["errors"] == []
    assert summary["dry_run"] is False
    assert "nodegroup_scaled_to" not in summary


def test_plain_stop_counts():
    summary = lf.run(make_cfg(action="stop"))
    assert summary["ec2_stopped"] == 2
    assert summary["rds_stopped"] == 1
    assert summary["errors"] == []


def test_start_with_eks_scales_up():
    summary = lf.run(make_cfg(action="start", enable_eks_nodegroup=True,
                              eks_cluster_name="c", eks_nodegroup_name="ng"))
    assert summary["nodegroup_scaled_to"] == 3
    aws_resources.scale_nodegroup.assert_called_once_with("c", "ng", 3, 3, 3, False)


def test_stop_with_eks_scales_down():
    summary = lf.run(make_cfg(action="stop", enable_eks_nodegroup=True,
                              eks_cluster_name="c", eks_nodegroup_name="ng"))
    assert summary["nodegroup_scaled_to"] == 0
    aws_resources.scale_nodegroup.assert_called_once_with("c", "ng", 0, 1, 0, False)


def test_step_failure_is_isolated():
    aws_resources.start_ec2.side_effect = RuntimeError("boom")
    summary = lf.run(make_cfg(action="start"))
    assert any("ec2_start" in e for e in summary["errors"])
    assert summary["rds_started"] == 1
    assert summary["ec2_started"] == 0


def test_handler_returns_207_on_error(monkeypatch):
    aws_resources.stop_rds.side_effect = RuntimeError("nope")
    monkeypatch.setattr(lf, "load_config", lambda: make_cfg(action="stop"))
    resp = lf.lambda_handler({}, None)
    assert resp["statusCode"] == 207
    assert "with errors" in json.loads(resp["body"])["message"]


def test_handler_returns_200_on_success(monkeypatch):
    monkeypatch.setattr(lf, "load_config", lambda: make_cfg(action="start"))
    resp = lf.lambda_handler({}, None)
    assert resp["statusCode"] == 200
    assert "successfully" in json.loads(resp["body"])["message"]


def test_karpenter_teardown_order(monkeypatch):
    """On stop with karpenter, teardown runs before nodegroup scale-down."""
    calls = []
    monkeypatch.setattr(lf, "_karpenter_down", lambda cfg, s: calls.append("karpenter"))
    monkeypatch.setattr(aws_resources, "scale_nodegroup",
                        lambda *a, **k: calls.append("nodegroup"))
    lf.run(make_cfg(action="stop", enable_eks_nodegroup=True, enable_karpenter=True,
                    eks_cluster_name="c", eks_nodegroup_name="ng"))
    assert calls.index("karpenter") < calls.index("nodegroup")


# ---------- dry-run ----------

def test_dry_run_passes_flag_to_actions():
    """dry_run must reach the resource functions so they don't mutate AWS."""
    lf.run(make_cfg(action="stop", dry_run=True))
    # stop_ec2 called with dry_run=True (4th positional arg)
    args, kwargs = aws_resources.stop_ec2.call_args
    assert args[2] is True  # tag_key, tag_value, dry_run


def test_dry_run_skips_verification():
    """Verification must not run on dry-run (nothing actually changed)."""
    lf.run(make_cfg(action="start", verify=True, dry_run=True))
    aws_resources.wait_for_ec2_state.assert_not_called()


# ---------- verification ----------

def test_verify_runs_when_enabled():
    summary = lf.run(make_cfg(action="start", verify=True))
    aws_resources.wait_for_ec2_state.assert_called_once()
    assert summary["ec2_verified"] is True
    assert summary["rds_verified"] is True


# ---------- resource type toggles ----------

def test_ec2_disabled_skips_ec2():
    summary = lf.run(make_cfg(action="stop", enable_ec2=False))
    aws_resources.stop_ec2.assert_not_called()
    assert "ec2_stopped" not in summary


def test_clusters_and_ecs_on_stop():
    summary = lf.run(make_cfg(
        action="stop", enable_aurora=True, enable_docdb=True,
        enable_neptune=True, enable_ecs=True, ecs_cluster="c1",
    ))
    assert summary["aurora_stopped"] == 1
    assert summary["docdb_stopped"] == 1
    assert summary["neptune_stopped"] == 1
    assert summary["ecs_stopped"] == 2


def test_protection_tag_passed_on_stop():
    """stop_ec2 should receive the protect tag key/value so it can exclude."""
    lf.run(make_cfg(action="stop", protect_tag_key="DoNotStop", protect_tag_value="true"))
    args = aws_resources.stop_ec2.call_args[0]
    # (tag_key, tag_value, dry_run, protect_key, protect_value)
    assert args[3] == "DoNotStop"
    assert args[4] == "true"
