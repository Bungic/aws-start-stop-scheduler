"""iam-policy.json must allow what the code calls, and nothing more.

The calls are read from the source with `ast`, and botocore turns each method
name into the API name and the IAM prefix. No AWS access.
"""
import ast
import json
import pathlib

import boto3

ROOT = pathlib.Path(__file__).resolve().parents[1]
SOURCES = ["aws_resources.py", "eks_karpenter.py", "notifications.py", "lambda_function.py"]

# Variable names that hold a boto3 client. `client` is the cluster client:
# rds, docdb or neptune, which all authorise under the "rds" IAM prefix.
CLIENT_VARS = {"ec2": "ec2", "rds": "rds", "eks": "eks", "ecs": "ecs", "client": "rds"}

# Written by the Lambda runtime, not by this code.
RUNTIME_ACTIONS = {"logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"}


def _service_of(node):
    if isinstance(node, ast.Name):
        return CLIENT_VARS.get(node.id)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "client" and node.args):
        return node.args[0].value
    return None


def _calls_in_code():
    clients, actions = {}, set()
    for name in SOURCES:
        for node in ast.walk(ast.parse((ROOT / name).read_text())):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            service = _service_of(node.func.value)
            if not service:
                continue
            client = clients.setdefault(service, boto3.client(service, region_name="eu-west-1"))
            method = node.func.attr
            if method == "get_paginator":
                method = node.args[0].value
            api = client.meta.method_to_api_mapping.get(method)
            if api:
                actions.add(f"{client.meta.service_model.signing_name}:{api}")
    return actions


def _statements():
    return json.loads((ROOT / "iam-policy.json").read_text())["Statement"]


def _as_list(value):
    return value if isinstance(value, list) else [value]


def _policy_actions():
    return {a for s in _statements() for a in _as_list(s["Action"])}


def test_cluster_clients_authorise_as_rds():
    for service in ("docdb", "neptune"):
        model = boto3.client(service, region_name="eu-west-1").meta.service_model
        assert model.signing_name == "rds"


def test_policy_allows_exactly_what_the_code_calls():
    assert _policy_actions() - RUNTIME_ACTIONS == _calls_in_code()


def test_every_write_is_narrowed():
    """A write needs a tag condition or a named resource."""
    reads = ("Describe", "List")
    for statement in _statements():
        for action in _as_list(statement["Action"]):
            service, api = action.split(":")
            if service == "logs" or api.startswith(reads):
                continue
            tagged = any(k.startswith("aws:ResourceTag/")
                         for k in statement.get("Condition", {}).get("StringEquals", {}))
            named = all(not r.endswith(":*") and r != "*"
                        for r in _as_list(statement["Resource"]))
            assert tagged or named, action


def test_ecs_writes_need_the_schedule_tag():
    for statement in _statements():
        if {"ecs:UpdateService", "ecs:TagResource", "ecs:UntagResource"} & set(_as_list(statement["Action"])):
            assert statement["Condition"]["StringEquals"]["aws:ResourceTag/Stopper"] == "yes"
