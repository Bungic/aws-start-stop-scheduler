"""EC2/RDS/ECS/cluster start-stop and EKS scaling, over boto3 only.

Karpenter/Kubernetes lives in eks_karpenter.py so this stays importable without
the optional kubernetes package. Every mutating function takes dry_run; when
true it logs the intended change and returns the count without calling AWS.
"""
import logging
import time
from typing import Callable, Dict, List, TypeVar

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)

ec2 = boto3.client("ec2")
rds = boto3.client("rds")
eks = boto3.client("eks")
ecs = boto3.client("ecs")

T = TypeVar("T")

_RETRYABLE = {
    "Throttling",
    "ThrottlingException",
    "RequestLimitExceeded",
    "TooManyRequestsException",
    "ServiceUnavailable",
    "InternalError",
    "InternalFailure",
}


def with_retry(fn: Callable[[], T], attempts: int = 4, base_delay: float = 1.0) -> T:
    """Run fn with exponential backoff on transient AWS errors; raise others immediately."""
    last: Exception
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code not in _RETRYABLE or attempt == attempts:
                raise
            last = exc
            delay = base_delay * (2 ** (attempt - 1))
            logger.warning("transient %s, retry %d/%d in %.1fs", code, attempt, attempts, delay)
            time.sleep(delay)
    raise last  # pragma: no cover


def _has_tag(tags: List[Dict[str, str]], key: str, value: str) -> bool:
    return any(t.get("Key") == key and t.get("Value") == value for t in tags)


# ---------- EC2 ------------------------------------------------------------

def _describe_ec2(state: str, tag_key: str, tag_value: str) -> list:
    pages = ec2.get_paginator("describe_instances").paginate(
        Filters=[
            {"Name": "instance-state-name", "Values": [state]},
            {"Name": f"tag:{tag_key}", "Values": [tag_value]},
        ]
    )
    return [inst for page in pages for res in page["Reservations"] for inst in res["Instances"]]


def find_ec2_by_tag(
    state: str, tag_key: str, tag_value: str,
    protect_key: str = "", protect_value: str = "",
) -> List[str]:
    # A tag Filter can only require a tag (AND); excluding the protect tag is
    # done by inspecting each instance's own tags.
    ids = []
    for inst in _describe_ec2(state, tag_key, tag_value):
        if protect_key and _has_tag(inst.get("Tags", []), protect_key, protect_value):
            logger.info("skipping protected EC2 %s", inst["InstanceId"])
            continue
        ids.append(inst["InstanceId"])
    return ids


def start_ec2(tag_key: str, tag_value: str, dry_run: bool = False) -> int:
    ids = find_ec2_by_tag("stopped", tag_key, tag_value)
    if not ids:
        return 0
    if dry_run:
        logger.info("[dry-run] would start %d EC2: %s", len(ids), ids)
        return len(ids)
    with_retry(lambda: ec2.start_instances(InstanceIds=ids))
    logger.info("started %d EC2: %s", len(ids), ids)
    return len(ids)


def stop_ec2(tag_key: str, tag_value: str, dry_run: bool = False,
             protect_key: str = "", protect_value: str = "") -> int:
    ids = find_ec2_by_tag("running", tag_key, tag_value, protect_key, protect_value)
    if not ids:
        return 0
    if dry_run:
        logger.info("[dry-run] would stop %d EC2: %s", len(ids), ids)
        return len(ids)
    with_retry(lambda: ec2.stop_instances(InstanceIds=ids))
    logger.info("stopped %d EC2: %s", len(ids), ids)
    return len(ids)


# ---------- RDS instances --------------------------------------------------

def find_rds_by_tag(
    state: str, tag_key: str, tag_value: str,
    protect_key: str = "", protect_value: str = "",
) -> List[str]:
    ids: List[str] = []
    for page in rds.get_paginator("describe_db_instances").paginate():
        for db in page["DBInstances"]:
            if db["DBInstanceStatus"] != state:
                continue
            tags = rds.list_tags_for_resource(ResourceName=db["DBInstanceArn"])["TagList"]
            if not _has_tag(tags, tag_key, tag_value):
                continue
            if protect_key and _has_tag(tags, protect_key, protect_value):
                logger.info("skipping protected RDS %s", db["DBInstanceIdentifier"])
                continue
            ids.append(db["DBInstanceIdentifier"])
    return ids


def start_rds(tag_key: str, tag_value: str, dry_run: bool = False) -> int:
    ids = find_rds_by_tag("stopped", tag_key, tag_value)
    for db_id in ids:
        if dry_run:
            logger.info("[dry-run] would start RDS %s", db_id)
            continue
        try:
            with_retry(lambda db_id=db_id: rds.start_db_instance(DBInstanceIdentifier=db_id))
            logger.info("started RDS %s", db_id)
        except ClientError as exc:
            logger.error("failed to start RDS %s: %s", db_id, exc)
    return len(ids)


def stop_rds(tag_key: str, tag_value: str, dry_run: bool = False,
             protect_key: str = "", protect_value: str = "") -> int:
    ids = find_rds_by_tag("available", tag_key, tag_value, protect_key, protect_value)
    for db_id in ids:
        if dry_run:
            logger.info("[dry-run] would stop RDS %s", db_id)
            continue
        try:
            with_retry(lambda db_id=db_id: rds.stop_db_instance(DBInstanceIdentifier=db_id))
            logger.info("stopped RDS %s", db_id)
        except ClientError as exc:
            logger.error("failed to stop RDS %s: %s", db_id, exc)
    return len(ids)


# ---------- DB clusters (Aurora / DocumentDB / Neptune) --------------------
# All three speak the RDS-style cluster API; only the boto3 client differs.

def cluster_client(kind: str):
    if kind == "aurora":
        return rds
    if kind in ("docdb", "neptune"):
        return boto3.client(kind)
    raise ValueError(f"unknown cluster kind: {kind}")


def find_clusters_by_tag(
    client, state: str, tag_key: str, tag_value: str,
    protect_key: str = "", protect_value: str = "",
) -> List[str]:
    ids: List[str] = []
    for page in client.get_paginator("describe_db_clusters").paginate():
        for cl in page["DBClusters"]:
            if cl["Status"] != state:
                continue
            tags = client.list_tags_for_resource(ResourceName=cl["DBClusterArn"])["TagList"]
            if not _has_tag(tags, tag_key, tag_value):
                continue
            if protect_key and _has_tag(tags, protect_key, protect_value):
                logger.info("skipping protected cluster %s", cl["DBClusterIdentifier"])
                continue
            ids.append(cl["DBClusterIdentifier"])
    return ids


def start_clusters(client, tag_key: str, tag_value: str, dry_run: bool = False) -> int:
    ids = find_clusters_by_tag(client, "stopped", tag_key, tag_value)
    for cid in ids:
        if dry_run:
            logger.info("[dry-run] would start cluster %s", cid)
            continue
        try:
            with_retry(lambda cid=cid: client.start_db_cluster(DBClusterIdentifier=cid))
            logger.info("started cluster %s", cid)
        except ClientError as exc:
            logger.error("failed to start cluster %s: %s", cid, exc)
    return len(ids)


def stop_clusters(client, tag_key: str, tag_value: str, dry_run: bool = False,
                  protect_key: str = "", protect_value: str = "") -> int:
    ids = find_clusters_by_tag(client, "available", tag_key, tag_value, protect_key, protect_value)
    for cid in ids:
        if dry_run:
            logger.info("[dry-run] would stop cluster %s", cid)
            continue
        try:
            with_retry(lambda cid=cid: client.stop_db_cluster(DBClusterIdentifier=cid))
            logger.info("stopped cluster %s", cid)
        except ClientError as exc:
            logger.error("failed to stop cluster %s: %s", cid, exc)
    return len(ids)


# ---------- ECS services ---------------------------------------------------
# No stop/start; set desiredCount to 0 and remember the original on the
# service's own tag so start can restore it. No external store.

def _list_tagged_services(cluster: str, tag_key: str, tag_value: str) -> List[dict]:
    arns: List[str] = []
    for page in ecs.get_paginator("list_services").paginate(cluster=cluster):
        arns.extend(page["serviceArns"])
    tagged = []
    for i in range(0, len(arns), 10):  # describe_services takes <=10 ARNs
        services = ecs.describe_services(
            cluster=cluster, services=arns[i:i + 10], include=["TAGS"]
        )["services"]
        for svc in services:
            tags = [{"Key": t["key"], "Value": t["value"]} for t in svc.get("tags", [])]
            if _has_tag(tags, tag_key, tag_value):
                tagged.append({"svc": svc, "tags": tags})
    return tagged


def stop_ecs_services(cluster: str, tag_key: str, tag_value: str,
                      count_tag_key: str, dry_run: bool = False,
                      protect_key: str = "", protect_value: str = "") -> int:
    affected = 0
    for entry in _list_tagged_services(cluster, tag_key, tag_value):
        svc, tags = entry["svc"], entry["tags"]
        name = svc["serviceName"]
        if protect_key and _has_tag(tags, protect_key, protect_value):
            logger.info("skipping protected ECS service %s", name)
            continue
        current = svc["desiredCount"]
        if current == 0:
            continue
        if dry_run:
            logger.info("[dry-run] would scale ECS %s from %d to 0", name, current)
            affected += 1
            continue
        with_retry(lambda: ecs.tag_resource(
            resourceArn=svc["serviceArn"], tags=[{"key": count_tag_key, "value": str(current)}]
        ))
        with_retry(lambda: ecs.update_service(cluster=cluster, service=name, desiredCount=0))
        logger.info("scaled ECS %s from %d to 0", name, current)
        affected += 1
    return affected


def start_ecs_services(cluster: str, tag_key: str, tag_value: str,
                       count_tag_key: str, dry_run: bool = False) -> int:
    affected = 0
    for entry in _list_tagged_services(cluster, tag_key, tag_value):
        svc, tags = entry["svc"], entry["tags"]
        name = svc["serviceName"]
        saved = next((t["Value"] for t in tags if t["Key"] == count_tag_key), None)
        if saved is None:
            continue
        target = int(saved)
        if dry_run:
            logger.info("[dry-run] would restore ECS %s to %d", name, target)
            affected += 1
            continue
        with_retry(lambda: ecs.update_service(cluster=cluster, service=name, desiredCount=target))
        with_retry(lambda: ecs.untag_resource(resourceArn=svc["serviceArn"], tagKeys=[count_tag_key]))
        logger.info("restored ECS %s to %d", name, target)
        affected += 1
    return affected


# ---------- EKS managed node group ----------------------------------------

def scale_nodegroup(cluster: str, nodegroup: str, mn: int, mx: int, desired: int,
                    dry_run: bool = False) -> None:
    if dry_run:
        logger.info("[dry-run] would scale %s/%s to min=%d max=%d desired=%d",
                    cluster, nodegroup, mn, mx, desired)
        return
    with_retry(lambda: eks.update_nodegroup_config(
        clusterName=cluster, nodegroupName=nodegroup,
        scalingConfig={"minSize": mn, "maxSize": mx, "desiredSize": desired},
    ))
    logger.info("scaled %s/%s to min=%d max=%d desired=%d", cluster, nodegroup, mn, mx, desired)


def terminate_ec2_by_tag(tag_key: str, tag_value: str, dry_run: bool = False) -> int:
    # Empty value is a guard so we never match (and terminate) everything.
    if not tag_value:
        logger.info("karpenter node tag value empty, skipping termination")
        return 0
    pages = ec2.get_paginator("describe_instances").paginate(
        Filters=[
            {"Name": "instance-state-name", "Values": ["running"]},
            {"Name": f"tag:{tag_key}", "Values": [tag_value]},
        ]
    )
    ids = [inst["InstanceId"] for page in pages for res in page["Reservations"] for inst in res["Instances"]]
    if not ids:
        return 0
    if dry_run:
        logger.info("[dry-run] would terminate %d karpenter nodes: %s", len(ids), ids)
        return len(ids)
    with_retry(lambda: ec2.terminate_instances(InstanceIds=ids))
    logger.info("terminated %d karpenter nodes: %s", len(ids), ids)
    return len(ids)


# ---------- verification ---------------------------------------------------

def wait_for_ec2_state(ids: List[str], target: str, timeout: int) -> bool:
    if not ids:
        return True
    deadline = time.time() + timeout
    while time.time() < deadline:
        resp = ec2.describe_instances(InstanceIds=ids)
        states = [i["State"]["Name"] for r in resp["Reservations"] for i in r["Instances"]]
        if all(s == target for s in states):
            logger.info("verified %d EC2 reached %s", len(ids), target)
            return True
        time.sleep(5)
    logger.warning("timed out verifying EC2 reached %s", target)
    return False


def wait_for_rds_state(ids: List[str], target: str, timeout: int) -> bool:
    if not ids:
        return True
    deadline = time.time() + timeout
    while time.time() < deadline:
        statuses = [
            rds.describe_db_instances(DBInstanceIdentifier=i)["DBInstances"][0]["DBInstanceStatus"]
            for i in ids
        ]
        if all(s == target for s in statuses):
            logger.info("verified %d RDS reached %s", len(ids), target)
            return True
        time.sleep(10)
    logger.warning("timed out verifying RDS reached %s", target)
    return False
