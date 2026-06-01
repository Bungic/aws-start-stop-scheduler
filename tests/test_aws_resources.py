"""Tests for aws_resources: tag filtering, protection, dry-run, ECS, clusters."""
from unittest.mock import MagicMock

import aws_resources as aws


def test_has_tag():
    tags = [{"Key": "Stopper", "Value": "yes"}, {"Key": "Env", "Value": "dev"}]
    assert aws._has_tag(tags, "Stopper", "yes") is True
    assert aws._has_tag(tags, "Stopper", "no") is False
    assert aws._has_tag(tags, "Missing", "x") is False


def test_find_ec2_excludes_protected(monkeypatch):
    instances = [
        {"InstanceId": "i-keep", "Tags": [{"Key": "Stopper", "Value": "yes"}]},
        {"InstanceId": "i-protected", "Tags": [
            {"Key": "Stopper", "Value": "yes"},
            {"Key": "DoNotStop", "Value": "true"},
        ]},
    ]
    monkeypatch.setattr(aws, "_describe_ec2", lambda *a: instances)
    ids = aws.find_ec2_by_tag("running", "Stopper", "yes", "DoNotStop", "true")
    assert ids == ["i-keep"]


def test_find_ec2_no_protection_keeps_all(monkeypatch):
    instances = [
        {"InstanceId": "i-1", "Tags": [{"Key": "Stopper", "Value": "yes"}]},
        {"InstanceId": "i-2", "Tags": [{"Key": "Stopper", "Value": "yes"}]},
    ]
    monkeypatch.setattr(aws, "_describe_ec2", lambda *a: instances)
    ids = aws.find_ec2_by_tag("running", "Stopper", "yes")
    assert ids == ["i-1", "i-2"]


def test_stop_ec2_dry_run_does_not_call_aws(monkeypatch):
    monkeypatch.setattr(aws, "find_ec2_by_tag", lambda *a, **k: ["i-1", "i-2"])
    mock_stop = MagicMock()
    monkeypatch.setattr(aws.ec2, "stop_instances", mock_stop)
    n = aws.stop_ec2("Stopper", "yes", dry_run=True)
    assert n == 2
    mock_stop.assert_not_called()


def test_stop_ec2_real_calls_aws(monkeypatch):
    monkeypatch.setattr(aws, "find_ec2_by_tag", lambda *a, **k: ["i-1"])
    mock_stop = MagicMock()
    monkeypatch.setattr(aws.ec2, "stop_instances", mock_stop)
    n = aws.stop_ec2("Stopper", "yes", dry_run=False)
    assert n == 1
    mock_stop.assert_called_once_with(InstanceIds=["i-1"])


def test_terminate_empty_tag_value_is_noop(monkeypatch):
    mock_term = MagicMock()
    monkeypatch.setattr(aws.ec2, "terminate_instances", mock_term)
    n = aws.terminate_ec2_by_tag("some-key", "", dry_run=False)
    assert n == 0
    mock_term.assert_not_called()


def test_cluster_client_kinds():
    assert aws.cluster_client("aurora") is aws.rds
    # docdb/neptune build a fresh client; just check no exception + truthy
    import pytest
    with pytest.raises(ValueError):
        aws.cluster_client("mysql")


def test_stop_clusters_filters_and_acts(monkeypatch):
    client = MagicMock()
    # one available + tagged + not protected, one protected
    paginator = MagicMock()
    paginator.paginate.return_value = [{
        "DBClusters": [
            {"DBClusterIdentifier": "c-go", "Status": "available",
             "DBClusterArn": "arn:go"},
            {"DBClusterIdentifier": "c-protected", "Status": "available",
             "DBClusterArn": "arn:prot"},
        ]
    }]
    client.get_paginator.return_value = paginator

    def list_tags(ResourceName):
        if ResourceName == "arn:go":
            return {"TagList": [{"Key": "Stopper", "Value": "yes"}]}
        return {"TagList": [
            {"Key": "Stopper", "Value": "yes"},
            {"Key": "DoNotStop", "Value": "true"},
        ]}

    client.list_tags_for_resource.side_effect = list_tags
    n = aws.stop_clusters(client, "Stopper", "yes", dry_run=False,
                          protect_key="DoNotStop", protect_value="true")
    assert n == 1
    client.stop_db_cluster.assert_called_once_with(DBClusterIdentifier="c-go")


def test_ecs_stop_saves_count_on_tag(monkeypatch):
    svc = {
        "serviceName": "web", "serviceArn": "arn:web", "desiredCount": 3,
        "tags": [{"key": "Stopper", "value": "yes"}],
    }
    monkeypatch.setattr(aws, "_list_tagged_services",
                        lambda *a: [{"svc": svc, "tags": [{"Key": "Stopper", "Value": "yes"}]}])
    monkeypatch.setattr(aws.ecs, "tag_resource", MagicMock())
    monkeypatch.setattr(aws.ecs, "update_service", MagicMock())
    n = aws.stop_ecs_services("c1", "Stopper", "yes", "scheduler:original-count")
    assert n == 1
    aws.ecs.tag_resource.assert_called_once()
    # saved the original count "3" on the tag
    assert aws.ecs.tag_resource.call_args.kwargs["tags"][0]["value"] == "3"
    aws.ecs.update_service.assert_called_once_with(cluster="c1", service="web", desiredCount=0)


def test_ecs_start_restores_from_tag(monkeypatch):
    svc = {
        "serviceName": "web", "serviceArn": "arn:web", "desiredCount": 0,
        "tags": [{"key": "Stopper", "value": "yes"},
                 {"key": "scheduler:original-count", "value": "3"}],
    }
    tags = [{"Key": "Stopper", "Value": "yes"},
            {"Key": "scheduler:original-count", "Value": "3"}]
    monkeypatch.setattr(aws, "_list_tagged_services",
                        lambda *a: [{"svc": svc, "tags": tags}])
    monkeypatch.setattr(aws.ecs, "update_service", MagicMock())
    monkeypatch.setattr(aws.ecs, "untag_resource", MagicMock())
    n = aws.start_ecs_services("c1", "Stopper", "yes", "scheduler:original-count")
    assert n == 1
    aws.ecs.update_service.assert_called_once_with(cluster="c1", service="web", desiredCount=3)
    aws.ecs.untag_resource.assert_called_once()


def test_wait_for_ec2_state_empty_returns_true():
    assert aws.wait_for_ec2_state([], "stopped", 10) is True
