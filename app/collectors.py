"""Per-component cost collectors.

Each collector returns {service_name: monthly_usd}. Anything that cannot be
attributed to a workload is returned under cfg.shared_bucket so that the sum of
all series still equals the real bill - silently dropping unmapped spend is how
showback dashboards end up lying.
"""
from __future__ import annotations

import datetime
import logging
import re
from typing import Dict

import boto3
from kubernetes import client as k8s_client
from kubernetes import config as k8s_config

from . import pricing
from .config import HOURS_PER_MONTH, Config

log = logging.getLogger(__name__)

# ElastiCache appends a shard/replica suffix (-001, -002-003) to the cluster id.
_REPLICA_SUFFIX = re.compile(r"-\d{3,4}(-\d{3})?$")


def _cpu_to_millicores(value: str) -> float:
    value = str(value)
    if value.endswith("m"):
        return float(value[:-1])
    if value.endswith("n"):
        return float(value[:-1]) / 1e6
    return float(value) * 1000


def _memory_to_mib(value: str) -> float:
    value = str(value)
    units = {
        "Ki": 1 / 1024, "Mi": 1, "Gi": 1024, "Ti": 1024 * 1024,
        "K": 1000 / 1048576, "M": 1e6 / 1048576, "G": 1e9 / 1048576, "T": 1e12 / 1048576,
    }
    for suffix, factor in units.items():
        if value.endswith(suffix):
            return float(value[: -len(suffix)]) * factor
    return float(value) / 1048576.0


def load_kube_config() -> None:
    """Works both in-cluster and from a laptop with a kubeconfig."""
    try:
        k8s_config.load_incluster_config()
    except k8s_config.ConfigException:
        k8s_config.load_kube_config()


def collect_compute(cfg: Config) -> tuple[Dict[str, float], float, float, float]:
    """Allocate the fixed compute pool across deployments.

    Returns (costs, pool_monthly, rate_per_vcpu, rate_per_gib).

    The allocation key is `limits x replicas`, not actual usage. That is a
    deliberate choice: limits are what the scheduler reserves, so they are what
    denies capacity to everyone else. Charging on usage lets an over-provisioned
    service look cheap while it holds the cluster hostage.
    """
    apps = k8s_client.AppsV1Api()

    requested: Dict[str, tuple[float, float]] = {}
    for namespace in cfg.namespaces:
        for dep in apps.list_namespaced_deployment(namespace).items:
            replicas = dep.spec.replicas or 0
            vcpu = gib = 0.0
            for container in dep.spec.template.spec.containers:
                limits = (container.resources.limits or {}) if container.resources else {}
                if limits.get("cpu"):
                    vcpu += _cpu_to_millicores(limits["cpu"])
                if limits.get("memory"):
                    gib += _memory_to_mib(limits["memory"])
            requested[dep.metadata.name] = (vcpu * replicas / 1000.0, gib * replicas / 1024.0)

    pool = cfg.compute.monthly_total()
    cpu_fraction, ram_fraction = cfg.compute.split()

    total_vcpu = sum(v for v, _ in requested.values()) or 1.0
    total_gib = sum(g for _, g in requested.values()) or 1.0

    rate_per_vcpu = pool * cpu_fraction / total_vcpu
    rate_per_gib = pool * ram_fraction / total_gib

    costs = {
        name: vcpu * rate_per_vcpu + gib * rate_per_gib
        for name, (vcpu, gib) in requested.items()
    }
    return costs, pool, rate_per_vcpu, rate_per_gib


def collect_rds(cfg: Config) -> Dict[str, float]:
    out: Dict[str, float] = {}
    rds = boto3.client("rds", region_name=cfg.region)
    paginator = rds.get_paginator("describe_db_instances")

    for page in paginator.paginate():
        for db in page["DBInstances"]:
            hourly = pricing.rds_hourly(
                db["DBInstanceClass"], db["Engine"], db["MultiAZ"], cfg.location
            )
            cost = hourly * HOURS_PER_MONTH

            gb = db.get("AllocatedStorage", 0) or 0
            gb_rate = pricing.rds_storage_gb_month(db.get("StorageType", "gp3"), cfg.location)
            cost += gb * gb_rate * (2 if db["MultiAZ"] else 1)

            service = cfg.rds_map.get(db["DBInstanceIdentifier"], cfg.shared_bucket)
            out[service] = out.get(service, 0.0) + cost
    return out


def collect_elasticache(cfg: Config) -> Dict[str, float]:
    out: Dict[str, float] = {}
    ec = boto3.client("elasticache", region_name=cfg.region)
    paginator = ec.get_paginator("describe_cache_clusters")

    for page in paginator.paginate(ShowCacheNodeInfo=True):
        for cluster in page["CacheClusters"]:
            node_type = cluster["CacheNodeType"]
            nodes = cluster.get("NumCacheNodes", 1)
            engine = cluster.get("Engine", "redis")

            hourly = pricing.elasticache_hourly(node_type, engine, cfg.location)
            logical = _REPLICA_SUFFIX.sub("", cluster["CacheClusterId"])
            service = cfg.elasticache_map.get(logical, cfg.shared_bucket)
            out[service] = out.get(service, 0.0) + hourly * HOURS_PER_MONTH * nodes
    return out


def collect_dynamodb(cfg: Config) -> Dict[str, float]:
    """On-demand DynamoDB priced from trailing-30d consumed capacity."""
    if not cfg.dynamodb_map:
        return {}

    rates = cfg.dynamodb_rates
    read_rate = float(rates.get("read_request_unit", 0.0))
    write_rate = float(rates.get("write_request_unit", 0.0))
    storage_rate = float(rates.get("storage_gb_month", 0.0))

    ddb = boto3.client("dynamodb", region_name=cfg.region)
    cw = boto3.client("cloudwatch", region_name=cfg.region)
    end = datetime.datetime.now(datetime.timezone.utc)
    start = end - datetime.timedelta(days=30)

    def consumed(table: str, metric: str) -> float:
        resp = cw.get_metric_statistics(
            Namespace="AWS/DynamoDB",
            MetricName=metric,
            Dimensions=[{"Name": "TableName", "Value": table}],
            StartTime=start,
            EndTime=end,
            Period=86400,
            Statistics=["Sum"],
        )
        return sum(point["Sum"] for point in resp["Datapoints"])

    out: Dict[str, float] = {}
    for table, service in cfg.dynamodb_map.items():
        try:
            described = ddb.describe_table(TableName=table)["Table"]
            gb = described.get("TableSizeBytes", 0) / 1e9
            reads = consumed(table, "ConsumedReadCapacityUnits")
            writes = consumed(table, "ConsumedWriteCapacityUnits")
            cost = reads * read_rate + writes * write_rate + gb * storage_rate
            out[service] = out.get(service, 0.0) + cost
        except ddb.exceptions.ResourceNotFoundException:
            log.warning("dynamodb table %s not found - skipping", table)
        except Exception:
            log.exception("failed to price dynamodb table %s", table)
    return out
