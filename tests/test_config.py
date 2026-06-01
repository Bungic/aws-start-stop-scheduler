import pytest

from config import load_config


def _base_env(monkeypatch):
    for k in list(__import__("os").environ):
        if k.startswith(("ACTION", "ENABLE_", "EKS_", "NODEGROUP_", "KARPENTER_",
                         "SCHEDULE_", "SNS_", "LOG_")):
            monkeypatch.delenv(k, raising=False)


def test_action_required(monkeypatch):
    _base_env(monkeypatch)
    with pytest.raises(RuntimeError, match="ACTION"):
        load_config()


def test_action_must_be_valid(monkeypatch):
    _base_env(monkeypatch)
    monkeypatch.setenv("ACTION", "restart")
    with pytest.raises(RuntimeError, match="start.*stop"):
        load_config()


def test_defaults(monkeypatch):
    _base_env(monkeypatch)
    monkeypatch.setenv("ACTION", "start")
    cfg = load_config()
    assert cfg.action == "start"
    assert cfg.tag_key == "Stopper"
    assert cfg.tag_value == "yes"
    assert cfg.enable_eks_nodegroup is False
    assert cfg.enable_karpenter is False
    assert cfg.nodegroup_desired == 3
    assert cfg.sns_topic_arn is None


def test_eks_requires_cluster_name(monkeypatch):
    _base_env(monkeypatch)
    monkeypatch.setenv("ACTION", "stop")
    monkeypatch.setenv("ENABLE_EKS_NODEGROUP", "true")
    monkeypatch.delenv("EKS_CLUSTER_NAME", raising=False)
    with pytest.raises(RuntimeError, match="EKS_CLUSTER_NAME"):
        load_config()


def test_eks_requires_nodegroup_name(monkeypatch):
    _base_env(monkeypatch)
    monkeypatch.setenv("ACTION", "stop")
    monkeypatch.setenv("ENABLE_EKS_NODEGROUP", "true")
    monkeypatch.setenv("EKS_CLUSTER_NAME", "c1")
    monkeypatch.delenv("EKS_NODEGROUP_NAME", raising=False)
    with pytest.raises(RuntimeError, match="EKS_NODEGROUP_NAME"):
        load_config()


def test_karpenter_requires_cluster_name(monkeypatch):
    _base_env(monkeypatch)
    monkeypatch.setenv("ACTION", "stop")
    monkeypatch.setenv("ENABLE_KARPENTER", "true")
    with pytest.raises(RuntimeError, match="EKS_CLUSTER_NAME"):
        load_config()


def test_full_overrides(monkeypatch):
    _base_env(monkeypatch)
    monkeypatch.setenv("ACTION", "start")
    monkeypatch.setenv("ENABLE_EKS_NODEGROUP", "yes")
    monkeypatch.setenv("ENABLE_KARPENTER", "1")
    monkeypatch.setenv("EKS_CLUSTER_NAME", "prod-cluster")
    monkeypatch.setenv("EKS_NODEGROUP_NAME", "ng-1")
    monkeypatch.setenv("SCHEDULE_TAG_KEY", "Schedule")
    monkeypatch.setenv("SCHEDULE_TAG_VALUE", "auto")
    monkeypatch.setenv("NODEGROUP_START_DESIRED", "5")
    monkeypatch.setenv("KARPENTER_REPLICAS", "3")
    monkeypatch.setenv("SNS_TOPIC_ARN", "arn:aws:sns:eu-west-1:1:topic")
    cfg = load_config()
    assert cfg.enable_eks_nodegroup and cfg.enable_karpenter
    assert cfg.eks_cluster_name == "prod-cluster"
    assert cfg.tag_key == "Schedule"
    assert cfg.nodegroup_desired == 5
    assert cfg.karpenter_replicas == 3
    assert cfg.sns_topic_arn.endswith(":topic")
