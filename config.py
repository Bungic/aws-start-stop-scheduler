"""Environment-driven configuration with fail-fast validation."""
import os
from dataclasses import dataclass
from typing import Optional


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required but not set.")
    return value


def _optional(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class Config:
    action: str
    dry_run: bool
    verify: bool
    verify_timeout_sec: int

    tag_key: str
    tag_value: str
    protect_tag_key: str
    protect_tag_value: str

    enable_ec2: bool
    enable_rds: bool
    enable_ecs: bool
    enable_aurora: bool
    enable_docdb: bool
    enable_neptune: bool

    ecs_cluster: str
    ecs_count_tag_key: str

    enable_eks_nodegroup: bool
    eks_cluster_name: str
    eks_nodegroup_name: str
    nodegroup_min: int
    nodegroup_max: int
    nodegroup_desired: int
    nodegroup_stop_min: int
    nodegroup_stop_max: int
    nodegroup_stop_desired: int

    enable_karpenter: bool
    karpenter_namespace: str
    karpenter_deployment: str
    karpenter_replicas: int
    karpenter_node_tag_key: str
    karpenter_node_tag_value: str

    sns_topic_arn: Optional[str]
    log_level: str

    def __post_init__(self):
        if self.action not in ("start", "stop"):
            raise RuntimeError(f"ACTION must be 'start' or 'stop', got '{self.action}'.")


def load_config() -> Config:
    enable_eks = _flag("ENABLE_EKS_NODEGROUP", False)
    enable_karpenter = _flag("ENABLE_KARPENTER", False)
    enable_ecs = _flag("ENABLE_ECS", False)

    # Cluster/group names are only mandatory once the feature that needs them is on.
    eks_cluster_name = (
        _required("EKS_CLUSTER_NAME")
        if enable_eks or enable_karpenter
        else _optional("EKS_CLUSTER_NAME")
    )
    eks_nodegroup_name = (
        _required("EKS_NODEGROUP_NAME") if enable_eks else _optional("EKS_NODEGROUP_NAME")
    )
    ecs_cluster = _required("ECS_CLUSTER") if enable_ecs else _optional("ECS_CLUSTER")

    return Config(
        action=_required("ACTION").lower(),
        dry_run=_flag("DRY_RUN", False),
        verify=_flag("VERIFY_STATE", False),
        verify_timeout_sec=_int("VERIFY_TIMEOUT_SEC", 120),
        tag_key=_optional("SCHEDULE_TAG_KEY", "Stopper"),
        tag_value=_optional("SCHEDULE_TAG_VALUE", "yes"),
        protect_tag_key=_optional("PROTECT_TAG_KEY", "DoNotStop"),
        protect_tag_value=_optional("PROTECT_TAG_VALUE", "true"),
        enable_ec2=_flag("ENABLE_EC2", True),
        enable_rds=_flag("ENABLE_RDS", True),
        enable_ecs=enable_ecs,
        enable_aurora=_flag("ENABLE_AURORA", False),
        enable_docdb=_flag("ENABLE_DOCDB", False),
        enable_neptune=_flag("ENABLE_NEPTUNE", False),
        ecs_cluster=ecs_cluster,
        ecs_count_tag_key=_optional("ECS_COUNT_TAG_KEY", "scheduler:original-count"),
        enable_eks_nodegroup=enable_eks,
        eks_cluster_name=eks_cluster_name,
        eks_nodegroup_name=eks_nodegroup_name,
        nodegroup_min=_int("NODEGROUP_START_MIN", 3),
        nodegroup_max=_int("NODEGROUP_START_MAX", 3),
        nodegroup_desired=_int("NODEGROUP_START_DESIRED", 3),
        nodegroup_stop_min=_int("NODEGROUP_STOP_MIN", 0),
        nodegroup_stop_max=_int("NODEGROUP_STOP_MAX", 1),
        nodegroup_stop_desired=_int("NODEGROUP_STOP_DESIRED", 0),
        enable_karpenter=enable_karpenter,
        karpenter_namespace=_optional("KARPENTER_NAMESPACE", "karpenter"),
        karpenter_deployment=_optional("KARPENTER_DEPLOYMENT", "karpenter"),
        karpenter_replicas=_int("KARPENTER_REPLICAS", 2),
        karpenter_node_tag_key=_optional("KARPENTER_NODE_TAG_KEY", "karpenter.k8s.aws/ec2nodeclass"),
        karpenter_node_tag_value=_optional("KARPENTER_NODE_TAG_VALUE", ""),
        sns_topic_arn=_optional("SNS_TOPIC_ARN") or None,
        log_level=_optional("LOG_LEVEL", "INFO").upper(),
    )
