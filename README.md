# EKS Cost Allocation Exporter

Prometheus exporter that answers **"what does each service actually cost us per month?"**
on EKS — including the managed dependencies (RDS, ElastiCache, DynamoDB) that
cluster-only cost tools ignore.

```
svccost_service_cost_usd{service="orders-api",component="compute",criticality="critical"}    1284.55
svccost_service_cost_usd{service="orders-api",component="rds",criticality="critical"}         612.30
svccost_service_cost_usd{service="orders-api",component="elasticache",criticality="critical"} 96.14
```

## Why this exists

Most Kubernetes cost tooling has two gaps that make the numbers unusable for a
real showback conversation:

**1. It prices nodes at on-demand rates.** If you hold Reserved Instances or a
Savings Plan, your bill is *fixed*. It does not drop when a pod scales down.
Pricing workloads at on-demand rates produces a number that reconciles with
nothing — not your invoice, not your budget.

**2. It stops at the cluster edge.** A service is not just its pods. It is its
pods *plus* the database, the cache, and the tables it owns. Report only compute
and every stateful service looks suspiciously cheap.

This exporter models both. It takes the amount you actually pay for capacity and
performs **full-absorption allocation** across everything running, then adds the
managed services each workload owns.

## The cost model

### Compute: fully absorbed, not metered

```
pool_monthly = node_count × node_hourly_rate × 730 + control_plane

              ┌─ cpu_fraction ─→ $/vCPU = pool × cpu_frac / Σ(vCPU limits)
pool_monthly ─┤
              └─ ram_fraction ─→ $/GiB  = pool × ram_frac / Σ(GiB limits)

service_cost = (vCPU limits × replicas × $/vCPU)
             + (GiB  limits × replicas × $/GiB)
```

Three deliberate choices, each of which is arguable — so here is the reasoning:

- **Allocation key is `limits × replicas`, not usage.** Limits are what the
  scheduler reserves, so limits are what deny capacity to everyone else. Charging
  on usage lets an over-provisioned service look cheap while it holds the cluster
  hostage. Charging on limits makes right-sizing show up as a cost win, which is
  the behaviour you want to incentivise.

- **The pool is fully absorbed.** Every dollar of the reservation is allocated to
  something. Idle headroom is not free — it is spread across the tenants who
  could have used it. This is what makes the total reconcile with the invoice.

- **CPU/RAM split uses relative base rates.** A vCPU and a GiB are not worth the
  same, so splitting the pool 50/50 would overcharge memory-heavy workloads. The
  defaults (`0.031611` per vCPU, `0.004237` per GiB) mirror OpenCost's base rates;
  override them in config if your instance shape differs.

Running on-demand instead of reservations? Set `mode: on_demand` and put your
blended node rate in `node_hourly_rate`.

### Managed services: priced from live inventory

RDS and ElastiCache are priced from the AWS Price List API against live
inventory. DynamoDB uses trailing-30-day consumed capacity from CloudWatch, which
is the only honest way to price on-demand tables.

### Nothing is silently dropped

Every resource not mapped to a workload lands under `service="_shared_unallocated"`.
Sum every series and you get your real bill. A showback dashboard that quietly
discards 20% of spend is worse than no dashboard — people make decisions on it.

## Architecture

```
   ┌──────────────────────┐
   │  EKS control plane   │  Deployment specs (limits × replicas)
   └──────────┬───────────┘
              │ list deployments (RBAC: read-only)
              ▼
   ┌──────────────────────┐   DescribeDBInstances      ┌─────────────┐
   │                      │──────────────────────────► │  RDS        │
   │   cost-exporter      │   DescribeCacheClusters    ├─────────────┤
   │                      │──────────────────────────► │ ElastiCache │
   │  :9109/metrics       │   GetMetricStatistics      ├─────────────┤
   │                      │──────────────────────────► │  DynamoDB   │
   │                      │   GetProducts              ├─────────────┤
   └──────────┬───────────┘──────────────────────────► │ Price List  │
              │                                        └─────────────┘
              │ scrape                    all calls read-only, via IRSA
              ▼
   ┌──────────────────────┐        ┌──────────────────┐
   │ Prometheus / Alloy   │───────►│  Grafana         │
   └──────────────────────┘        └──────────────────┘
```

## Quick start

### 1. Configure

```bash
cp config/services.example.yaml config/services.yaml
$EDITOR config/services.yaml     # set region, node pool, and your resource → service maps
```

### 2. Run locally first

Point it at your current kubectl context and confirm the numbers look sane before
deploying anything:

```bash
make venv && source .venv/bin/activate
make run
make metrics        # in another shell
```

Sanity check: `svccost_compute_pool_usd` should match what you actually pay for
nodes. If it does not, the rest of the numbers are wrong too.

### 3. Create the AWS side

Terraform creates a read-only IAM policy, an IRSA role scoped to a single service
account, and (optionally) an ECR repo. **It expects an existing EKS cluster** —
creating one here would make trying this out slow and expensive.

```bash
cd deploy/terraform
terraform init
terraform apply -var cluster_name=my-eks-cluster
```

### 4. Build, push, deploy

```bash
make build
# docker tag / push to the ECR URL from terraform output

kubectl create configmap cost-exporter-config -n observability \
  --from-file=config.yaml=config/services.yaml

kubectl apply -f deploy/k8s/manifests.yaml     # set the role ARN + image first
```

`terraform output service_account_annotation` prints the exact command to wire up IRSA.

## Metrics

| Metric | Type | Description |
|---|---|---|
| `svccost_service_cost_usd{service,component,criticality}` | gauge | Monthly USD attributed to a service. `component` = `compute`\|`rds`\|`elasticache`\|`dynamodb` |
| `svccost_rate_per_vcpu_usd` | gauge | Current blended monthly rate per vCPU of limits |
| `svccost_rate_per_gib_usd` | gauge | Current blended monthly rate per GiB of limits |
| `svccost_compute_pool_usd` | gauge | Total modelled monthly compute pool |
| `svccost_last_success_timestamp_seconds` | gauge | Unix ts of last successful refresh |
| `svccost_refresh_failures_total` | gauge | Consecutive refresh failures |

Useful queries:

```promql
# Top 10 most expensive services
topk(10, sum by (service) (svccost_service_cost_usd))

# Spend on tier-1 services only
sum(svccost_service_cost_usd{criticality="critical"})

# How much are we NOT attributing?
sum(svccost_service_cost_usd{service="_shared_unallocated"})
  / sum(svccost_service_cost_usd)

# Alert: exporter data has gone stale
time() - svccost_last_success_timestamp_seconds > 7200
```

## Limitations

Worth stating plainly, because a cost tool that hides its assumptions is a
liability:

- **Estimates, not invoices.** Data transfer, EBS, NAT gateways, S3 and support
  are not modelled. Use this for *relative* attribution between services, and
  Cost Explorer for the absolute bill.
- **Deployments only.** StatefulSets, DaemonSets and Jobs are not counted toward
  the allocation denominator, so a DaemonSet-heavy cluster will over-charge
  Deployments. Extending `collect_compute` is straightforward.
- **List prices for managed services.** RDS/ElastiCache reservations are not
  reflected, so those components read high if you hold them.
- **Attribution is manual.** The resource → service maps are hand-maintained. A
  tag-based lookup would scale better; this is a deliberate v1 simplification.

## Repository layout

```
app/                 exporter source (config / pricing / collectors / main)
config/              example configuration
deploy/terraform/    IAM read-only policy, IRSA role, optional ECR
deploy/k8s/          namespace, RBAC, ConfigMap, Deployment, Service
dashboards/          importable Grafana dashboard
```

## License

MIT — see [LICENSE](LICENSE).
