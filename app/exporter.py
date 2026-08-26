#!/usr/bin/env python3
"""Per-service cost exporter for EKS.

Recomputes monthly cost per workload on an interval and exposes it as Prometheus
gauges. See README.md for the cost model and its assumptions.
"""
from __future__ import annotations

import logging
import os
import sys
import time

from prometheus_client import Gauge, start_http_server

from . import collectors
from .config import Config, load

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("cost-exporter")


class Metrics:
    def __init__(self, prefix: str):
        self.service_cost = Gauge(
            f"{prefix}_service_cost_usd",
            "Estimated monthly cost in USD attributed to a service",
            ["service", "component", "criticality"],
        )
        self.rate_vcpu = Gauge(
            f"{prefix}_rate_per_vcpu_usd", "Monthly USD per vCPU of limits"
        )
        self.rate_gib = Gauge(
            f"{prefix}_rate_per_gib_usd", "Monthly USD per GiB of limits"
        )
        self.pool_total = Gauge(
            f"{prefix}_compute_pool_usd", "Monthly cost of the cluster compute pool"
        )
        self.last_success = Gauge(
            f"{prefix}_last_success_timestamp_seconds",
            "Unix timestamp of the last successful refresh",
        )
        self.refresh_failures = Gauge(
            f"{prefix}_refresh_failures_total", "Consecutive refresh failures"
        )


def refresh(cfg: Config, metrics: Metrics) -> None:
    compute, pool, rate_vcpu, rate_gib = collectors.collect_compute(cfg)

    results = {
        "compute": compute,
        "rds": collectors.collect_rds(cfg),
        "elasticache": collectors.collect_elasticache(cfg),
        "dynamodb": collectors.collect_dynamodb(cfg),
    }

    # clear() drops series for workloads that no longer exist, so a deleted
    # deployment stops reporting instead of freezing at its last value.
    metrics.service_cost.clear()
    for component, mapping in results.items():
        for service, cost in mapping.items():
            metrics.service_cost.labels(
                service=service,
                component=component,
                criticality=cfg.criticality.get(service, "unclassified"),
            ).set(round(cost, 4))

    metrics.rate_vcpu.set(rate_vcpu)
    metrics.rate_gib.set(rate_gib)
    metrics.pool_total.set(pool)
    metrics.last_success.set(time.time())

    total = sum(sum(m.values()) for m in results.values())
    services = {s for m in results.values() for s in m}
    log.info(
        "refresh ok pool=$%.0f total=$%.0f services=%d", pool, total, len(services)
    )


def main() -> int:
    cfg = load()
    metrics = Metrics(cfg.metric_prefix)
    collectors.load_kube_config()

    start_http_server(cfg.metrics_port)
    log.info(
        "listening on :%d/metrics refresh=%ds region=%s",
        cfg.metrics_port, cfg.refresh_seconds, cfg.region,
    )

    failures = 0
    while True:
        try:
            refresh(cfg, metrics)
            failures = 0
        except Exception:
            failures += 1
            log.exception("refresh failed (%d consecutive)", failures)
        metrics.refresh_failures.set(failures)
        time.sleep(cfg.refresh_seconds)


if __name__ == "__main__":
    sys.exit(main())
