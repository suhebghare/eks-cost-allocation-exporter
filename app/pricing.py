"""Thin cached wrapper over the AWS Price List API.

Rates change rarely, so every lookup is memoised for the process lifetime. The
Pricing API only lives in us-east-1 regardless of the region being priced.
"""
from __future__ import annotations

import json
from functools import lru_cache
from typing import Iterable

import boto3

_ENGINE_NAMES = {
    "mysql": "MySQL",
    "postgres": "PostgreSQL",
    "mariadb": "MariaDB",
    "aurora-mysql": "Aurora MySQL",
    "aurora-postgresql": "Aurora PostgreSQL",
}

_VOLUME_NAMES = {
    "gp2": "General Purpose",
    "gp3": "General Purpose-GP3",
    "io1": "Provisioned IOPS",
    "io2": "Provisioned IOPS",
}


def _client():
    return boto3.client("pricing", region_name="us-east-1")


def _first_hourly(price_list: Iterable[str]) -> float:
    """Pull the first on-demand hourly rate out of a Price List response."""
    for item in price_list:
        doc = json.loads(item)
        for term in doc.get("terms", {}).get("OnDemand", {}).values():
            for dimension in term.get("priceDimensions", {}).values():
                if dimension.get("unit") in ("Hrs", "Hours"):
                    return float(dimension["pricePerUnit"]["USD"])
    return 0.0


def _match(field: str, value: str) -> dict:
    return {"Type": "TERM_MATCH", "Field": field, "Value": value}


@lru_cache(maxsize=256)
def rds_hourly(instance_class: str, engine: str, multi_az: bool, location: str) -> float:
    filters = [
        _match("instanceType", instance_class),
        _match("databaseEngine", _ENGINE_NAMES.get(engine, engine)),
        _match("deploymentOption", "Multi-AZ" if multi_az else "Single-AZ"),
        _match("location", location),
    ]
    resp = _client().get_products(ServiceCode="AmazonRDS", Filters=filters, MaxResults=100)
    return _first_hourly(resp["PriceList"])


@lru_cache(maxsize=256)
def rds_storage_gb_month(volume_type: str, location: str) -> float:
    filters = [
        _match("volumeType", _VOLUME_NAMES.get(volume_type, "General Purpose")),
        _match("location", location),
        _match("deploymentOption", "Single-AZ"),
    ]
    resp = _client().get_products(ServiceCode="AmazonRDS", Filters=filters, MaxResults=100)
    for item in resp["PriceList"]:
        doc = json.loads(item)
        for term in doc.get("terms", {}).get("OnDemand", {}).values():
            for dimension in term.get("priceDimensions", {}).values():
                if "GB-Mo" in dimension.get("unit", ""):
                    return float(dimension["pricePerUnit"]["USD"])
    return 0.0


@lru_cache(maxsize=256)
def elasticache_hourly(node_type: str, engine: str, location: str) -> float:
    filters = [
        _match("instanceType", node_type),
        _match("location", location),
        _match("cacheEngine", engine.capitalize()),
    ]
    resp = _client().get_products(ServiceCode="AmazonElastiCache", Filters=filters, MaxResults=100)
    return _first_hourly(resp["PriceList"])
