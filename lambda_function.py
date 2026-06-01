"""Start/stop scheduler entry point.

One codebase, two deploys: ACTION=start (starter) and ACTION=stop (stopper).
Each step is isolated; a partial failure yields HTTP 207 with a per-step
summary. DRY_RUN reports intended actions without mutating AWS.
"""
import json
import logging
import sys

from config import load_config
import aws_resources as aws
from notifications import publish_summary


def _setup_logging(level: str) -> None:
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
    root.addHandler(handler)
    try:
        root.setLevel(level)
    except ValueError:
        root.setLevel(logging.INFO)


def _step(summary: dict, name: str, fn):
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - every step is deliberately isolated
        logging.getLogger(__name__).error("%s failed: %s", name, exc)
        summary["errors"].append(f"{name}: {exc}")
        return None


def _run_start(cfg, summary):
    d = cfg.dry_run
    if cfg.enable_ec2:
        summary["ec2_started"] = _step(summary, "ec2_start",
            lambda: aws.start_ec2(cfg.tag_key, cfg.tag_value, d)) or 0
    if cfg.enable_rds:
        summary["rds_started"] = _step(summary, "rds_start",
            lambda: aws.start_rds(cfg.tag_key, cfg.tag_value, d)) or 0

    for kind, enabled in (("aurora", cfg.enable_aurora), ("docdb", cfg.enable_docdb),
                          ("neptune", cfg.enable_neptune)):
        if enabled:
            summary[f"{kind}_started"] = _step(summary, f"{kind}_start",
                lambda kind=kind: aws.start_clusters(
                    aws.cluster_client(kind), cfg.tag_key, cfg.tag_value, d)) or 0

    if cfg.enable_ecs:
        summary["ecs_started"] = _step(summary, "ecs_start",
            lambda: aws.start_ecs_services(
                cfg.ecs_cluster, cfg.tag_key, cfg.tag_value, cfg.ecs_count_tag_key, d)) or 0

    if cfg.enable_eks_nodegroup:
        _step(summary, "nodegroup_scale_up", lambda: aws.scale_nodegroup(
            cfg.eks_cluster_name, cfg.eks_nodegroup_name,
            cfg.nodegroup_min, cfg.nodegroup_max, cfg.nodegroup_desired, d))
        summary["nodegroup_scaled_to"] = cfg.nodegroup_desired

    if cfg.enable_karpenter:
        _step(summary, "karpenter_scale_up", lambda: _karpenter_up(cfg, summary))

    if cfg.verify and not d:
        _verify(cfg, summary, "running", "available")


def _run_stop(cfg, summary):
    d = cfg.dry_run
    pk, pv = cfg.protect_tag_key, cfg.protect_tag_value

    # Tear Karpenter down first so it doesn't provision replacements mid-shutdown.
    if cfg.enable_karpenter:
        _step(summary, "karpenter_teardown", lambda: _karpenter_down(cfg, summary))

    if cfg.enable_eks_nodegroup:
        _step(summary, "nodegroup_scale_down", lambda: aws.scale_nodegroup(
            cfg.eks_cluster_name, cfg.eks_nodegroup_name,
            cfg.nodegroup_stop_min, cfg.nodegroup_stop_max, cfg.nodegroup_stop_desired, d))
        summary["nodegroup_scaled_to"] = cfg.nodegroup_stop_desired

    if cfg.enable_karpenter:
        summary["karpenter_nodes_terminated"] = _step(summary, "karpenter_node_terminate",
            lambda: aws.terminate_ec2_by_tag(
                cfg.karpenter_node_tag_key, cfg.karpenter_node_tag_value, d)) or 0

    if cfg.enable_ecs:
        summary["ecs_stopped"] = _step(summary, "ecs_stop",
            lambda: aws.stop_ecs_services(
                cfg.ecs_cluster, cfg.tag_key, cfg.tag_value, cfg.ecs_count_tag_key, d, pk, pv)) or 0

    for kind, enabled in (("aurora", cfg.enable_aurora), ("docdb", cfg.enable_docdb),
                          ("neptune", cfg.enable_neptune)):
        if enabled:
            summary[f"{kind}_stopped"] = _step(summary, f"{kind}_stop",
                lambda kind=kind: aws.stop_clusters(
                    aws.cluster_client(kind), cfg.tag_key, cfg.tag_value, d, pk, pv)) or 0

    if cfg.enable_ec2:
        summary["ec2_stopped"] = _step(summary, "ec2_stop",
            lambda: aws.stop_ec2(cfg.tag_key, cfg.tag_value, d, pk, pv)) or 0
    if cfg.enable_rds:
        summary["rds_stopped"] = _step(summary, "rds_stop",
            lambda: aws.stop_rds(cfg.tag_key, cfg.tag_value, d, pk, pv)) or 0

    if cfg.verify and not d:
        _verify(cfg, summary, "stopped", "stopped")


def _verify(cfg, summary, ec2_target, rds_target):
    if cfg.enable_ec2:
        ids = aws.find_ec2_by_tag(ec2_target, cfg.tag_key, cfg.tag_value)
        summary["ec2_verified"] = aws.wait_for_ec2_state(ids, ec2_target, cfg.verify_timeout_sec)
    if cfg.enable_rds:
        ids = aws.find_rds_by_tag(rds_target, cfg.tag_key, cfg.tag_value)
        summary["rds_verified"] = aws.wait_for_rds_state(ids, rds_target, cfg.verify_timeout_sec)


def _karpenter_up(cfg, summary):
    if cfg.dry_run:
        logging.getLogger(__name__).info("[dry-run] would scale karpenter to %d", cfg.karpenter_replicas)
        summary["karpenter_scaled_to"] = cfg.karpenter_replicas
        return
    from eks_karpenter import build_k8s_client, scale_karpenter
    api = build_k8s_client(cfg.eks_cluster_name)
    scale_karpenter(api, cfg.karpenter_namespace, cfg.karpenter_deployment, cfg.karpenter_replicas)
    summary["karpenter_scaled_to"] = cfg.karpenter_replicas


def _karpenter_down(cfg, summary):
    if cfg.dry_run:
        logging.getLogger(__name__).info("[dry-run] would scale karpenter to 0 + delete nodeclaims")
        summary["karpenter_scaled_to"] = 0
        return
    from eks_karpenter import build_k8s_client, scale_karpenter, delete_all_nodeclaims
    api = build_k8s_client(cfg.eks_cluster_name)
    scale_karpenter(api, cfg.karpenter_namespace, cfg.karpenter_deployment, 0)
    summary["karpenter_scaled_to"] = 0
    summary["nodeclaims_deleted"] = delete_all_nodeclaims(api)


def run(cfg) -> dict:
    summary: dict = {"dry_run": cfg.dry_run, "errors": []}
    (_run_start if cfg.action == "start" else _run_stop)(cfg, summary)
    return summary


def lambda_handler(event, context):  # noqa: ARG001 - Lambda signature
    cfg = load_config()
    _setup_logging(cfg.log_level)
    logging.getLogger(__name__).info(
        "action=%s dry_run=%s eks=%s karpenter=%s ecs=%s",
        cfg.action, cfg.dry_run, cfg.enable_eks_nodegroup, cfg.enable_karpenter, cfg.enable_ecs)

    summary = run(cfg)
    publish_summary(cfg.sns_topic_arn, cfg.action, summary)

    had_errors = bool(summary["errors"])
    prefix = "[dry-run] " if cfg.dry_run else ""
    msg = f"{prefix}{cfg.action} completed" + (" with errors" if had_errors else " successfully")
    return {"statusCode": 207 if had_errors else 200, "body": json.dumps({"message": msg, **summary})}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(run(load_config()))
