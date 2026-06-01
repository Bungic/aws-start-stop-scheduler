"""Karpenter/Kubernetes operations, lazy-imported so the kubernetes package
only loads when ENABLE_KARPENTER is on.

Auth follows `aws eks get-token`: a presigned STS GetCallerIdentity request with
the cluster name in x-k8s-aws-id, base64-url-encoded into a bearer token.
"""
import base64
import logging
import re

import boto3
from botocore.model import ServiceId
from botocore.signers import RequestSigner
from kubernetes import client as k8s_client
from kubernetes.client import ApiClient, Configuration

logger = logging.getLogger(__name__)

NODECLAIM_GROUP = "karpenter.sh"
NODECLAIM_VERSION = "v1"
NODECLAIM_PLURAL = "nodeclaims"


def _bearer_token(cluster_name: str) -> str:
    session = boto3.session.Session()
    region = session.region_name or "eu-west-1"
    signer = RequestSigner(
        ServiceId("sts"), region, "sts", "v4",
        session.get_credentials(), session.events,
    )
    signed_url = signer.generate_presigned_url(
        {
            "method": "GET",
            "url": f"https://sts.{region}.amazonaws.com/?Action=GetCallerIdentity&Version=2011-06-15",
            "body": {},
            "headers": {"x-k8s-aws-id": cluster_name},
            "context": {},
        },
        region_name=region,
        expires_in=60,
        operation_name="",
    )
    return "k8s-aws-v1." + re.sub(
        r"=*$", "", base64.urlsafe_b64encode(signed_url.encode()).decode()
    )


def build_k8s_client(cluster_name: str) -> ApiClient:
    """Authenticated Kubernetes ApiClient for the EKS cluster."""
    info = boto3.client("eks").describe_cluster(name=cluster_name)["cluster"]
    ca_path = "/tmp/eks_ca.crt"
    with open(ca_path, "wb") as f:
        f.write(base64.b64decode(info["certificateAuthority"]["data"]))

    cfg = Configuration()
    cfg.host = info["endpoint"]
    cfg.verify_ssl = True
    cfg.ssl_ca_cert = ca_path
    cfg.api_key = {"authorization": f"Bearer {_bearer_token(cluster_name)}"}
    return ApiClient(cfg)


def scale_karpenter(api: ApiClient, namespace: str, deployment: str, replicas: int) -> None:
    k8s_client.AppsV1Api(api).patch_namespaced_deployment(
        name=deployment,
        namespace=namespace,
        body={"spec": {"replicas": replicas}},
    )
    logger.info("scaled karpenter %s/%s to %d replicas", namespace, deployment, replicas)


def delete_all_nodeclaims(api: ApiClient) -> int:
    """Delete every NodeClaim so Karpenter releases its nodes. Returns count."""
    custom = k8s_client.CustomObjectsApi(api)
    items = custom.list_cluster_custom_object(
        group=NODECLAIM_GROUP, version=NODECLAIM_VERSION, plural=NODECLAIM_PLURAL
    ).get("items", [])

    deleted = 0
    for nc in items:
        name = nc["metadata"]["name"]
        try:
            custom.delete_cluster_custom_object(
                group=NODECLAIM_GROUP, version=NODECLAIM_VERSION,
                plural=NODECLAIM_PLURAL, name=name,
            )
            deleted += 1
            logger.info("deleted NodeClaim %s", name)
        except Exception as exc:
            logger.error("failed to delete NodeClaim %s: %s", name, exc)
    return deleted
