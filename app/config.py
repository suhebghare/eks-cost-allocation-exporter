"""Configuration loading and validation.

Everything that is site-specific lives in a YAML file (see config/services.example.yaml)
so the exporter image itself stays generic and shareable.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict

import yaml

# AWS Pricing API filters on a human-readable location, not a region code.
# Extend as needed - unknown regions fall back to `pricing_location` in the config file.
REGION_TO_LOCATION: Dict[str, str] = {
    "us-east-1": "US East (N. Virginia)",
    "us-east-2": "US East (Ohio)",
    "us-west-1": "US West (N. California)",
    "us-west-2": "US West (Oregon)",
    "eu-west-1": "EU (Ireland)",
    "eu-west-2": "EU (London)",
    "eu-central-1": "EU (Frankfurt)",
    "ap-south-1": "Asia Pacific (Mumbai)",
    "ap-southeast-1": "Asia Pacific (Singapore)",
    "ap-southeast-2": "Asia Pacific (Sydney)",
    "ap-northeast-1": "Asia Pacific (Tokyo)",
    "me-central-1": "Middle East (UAE)",
    "sa-east-1": "South America (Sao Paulo)",
}

HOURS_PER_MONTH = 730.0


@dataclass
class ComputePool:
    """How the cluster's compute bill is modelled.

    mode="reserved": you pay a flat monthly amount for a fixed node pool (RIs or
    Savings Plans). This is the honest model when capacity is pre-purchased: the
    bill does not change when a pod scales down, so the cost must be fully
    absorbed across whatever is running.

    mode="on_demand": cost is derived from live node inventory x on-demand rates.
    Simpler, but overstates spend if you hold reservations.
    """

    mode: str = "reserved"
    node_count: int = 0
    node_hourly_rate: float = 0.0
    control_plane_monthly: float = 73.0
    # Relative value of a vCPU vs a GiB of RAM, used to split the pool between
    # the two dimensions. Defaults mirror OpenCost's base rates.
    cpu_base_rate: float = 0.031611
    ram_base_rate: float = 0.004237
    node_vcpu: int = 16
    node_gib: int = 32

    def monthly_total(self) -> float:
        return self.node_count * self.node_hourly_rate * HOURS_PER_MONTH + self.control_plane_monthly

    def split(self) -> tuple[float, float]:
        """Return (cpu_fraction, ram_fraction) of the compute pool."""
        cpu_value = self.node_vcpu * self.cpu_base_rate
        ram_value = self.node_gib * self.ram_base_rate
        total = cpu_value + ram_value
        if total <= 0:
            return 0.5, 0.5
        return cpu_value / total, ram_value / total


@dataclass
class Config:
    region: str = "us-east-1"
    pricing_location: str = ""
    namespaces: list[str] = field(default_factory=lambda: ["default"])
    metric_prefix: str = "svccost"
    shared_bucket: str = "_shared_unallocated"
    refresh_seconds: int = 3600
    metrics_port: int = 9109
    compute: ComputePool = field(default_factory=ComputePool)
    rds_map: Dict[str, str] = field(default_factory=dict)
    elasticache_map: Dict[str, str] = field(default_factory=dict)
    dynamodb_map: Dict[str, str] = field(default_factory=dict)
    criticality: Dict[str, str] = field(default_factory=dict)
    dynamodb_rates: Dict[str, float] = field(default_factory=dict)

    @property
    def location(self) -> str:
        return self.pricing_location or REGION_TO_LOCATION.get(self.region, "")


def load(path: str | None = None) -> Config:
    path = path or os.getenv("CONFIG_PATH", "/etc/cost-exporter/config.yaml")
    with open(path, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}

    cfg = Config(
        region=os.getenv("AWS_REGION") or raw.get("region", "us-east-1"),
        pricing_location=raw.get("pricing_location", ""),
        namespaces=raw.get("namespaces", ["default"]),
        metric_prefix=raw.get("metric_prefix", "svccost"),
        shared_bucket=raw.get("shared_bucket", "_shared_unallocated"),
        refresh_seconds=int(os.getenv("REFRESH_SECONDS", raw.get("refresh_seconds", 3600))),
        metrics_port=int(os.getenv("METRICS_PORT", raw.get("metrics_port", 9109))),
        rds_map=raw.get("rds", {}) or {},
        elasticache_map=raw.get("elasticache", {}) or {},
        dynamodb_map=raw.get("dynamodb", {}) or {},
        criticality=raw.get("criticality", {}) or {},
        dynamodb_rates=raw.get("dynamodb_rates", {}) or {},
    )

    pool = raw.get("compute_pool", {}) or {}
    cfg.compute = ComputePool(
        mode=pool.get("mode", "reserved"),
        node_count=int(pool.get("node_count", 0)),
        node_hourly_rate=float(pool.get("node_hourly_rate", 0.0)),
        control_plane_monthly=float(pool.get("control_plane_monthly", 73.0)),
        cpu_base_rate=float(pool.get("cpu_base_rate", 0.031611)),
        ram_base_rate=float(pool.get("ram_base_rate", 0.004237)),
        node_vcpu=int(pool.get("node_vcpu", 16)),
        node_gib=int(pool.get("node_gib", 32)),
    )

    if not cfg.location:
        raise ValueError(
            f"No pricing location known for region {cfg.region!r}. "
            "Set `pricing_location` in the config file."
        )
    return cfg
