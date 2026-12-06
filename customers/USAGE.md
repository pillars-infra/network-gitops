# Declared usage report · 使用情況聲明

Pillars asks opted-in customers for a small usage report so we can see which
versions, platforms and cluster sizes are in use and prioritise work. It is
**off by default**, collects only the fields below, and stays inside your
cluster until Pillars reads it through the delivery identity you already
granted.

| Field | Example | Not collected |
| --- | --- | --- |
| `pillarsVersion` | `0.1.0-candidate.1` (declared in the overlay) | |
| `kubernetes.minor` | `1.33` | patch level, build |
| `kubernetes.distribution` | `k3s`, `rke2`, `eks`, `gke`, `aks`, `other` | |
| `platform.provider` | `hcloud` (providerID scheme only) | instance IDs, regions |
| `platform.architectures` | `["amd64"]` | |
| `scale.nodes` | `4-10` (bucket) | exact count |
| `observedHour` | `2026-12-06T18:00Z` | minutes, seconds |

Never collected: node names, IPs, labels, namespaces, workloads, Secrets,
events, logs or metrics. The collector's validator rejects any other field,
and Pillars re-validates the report before publishing it.

## How it works

```
customer cluster                                   Pillars (GitHub)
┌──────────────────────────────────────┐            ┌─────────────────────────────┐
│ CronJob usage-collector (every 6h)   │            │ customer-usage workflow     │
│  GET /version, LIST nodes            │            │  existing OIDC identity     │
│  → ConfigMap pillars-usage/          │◀── get ────│  can-i: only this ConfigMap │
│      usage-report  (you can read it) │            │  validate → artifact (7d)   │
└──────────────────────────────────────┘            │ pages → shields badge       │
                                                    └─────────────────────────────┘
```

* **No egress, no new secret in your cluster.** The collector never calls out.
* **Least privilege.** Collector: `list nodes`, `get /version`, `get/patch` on
  one ConfigMap. Pillars reader: `get` on that one ConfigMap; the workflow
  proves it cannot list ConfigMaps or read Secrets before reading.
* **What you see is what we read:**
  `kubectl get configmap -n pillars-usage usage-report -o jsonpath='{.data.report\.json}'`
* **Public output** is the badge text (version, Kubernetes minor, distribution,
  node bucket) and `customer-status/index.json`.

## Opt in / opt out

```sh
kubectl apply -k customers/collector/overlays/<customer>   # opt in (cluster admin, once)
kubectl delete namespace pillars-usage && \
  kubectl delete clusterrole,clusterrolebinding pillars-usage-collector   # opt out
```

After opt-out the badge turns `stale` after 24 hours and `not reporting` when
the last artifact expires (7 days).

---

**中文摘要**:預設關閉。客戶叢集管理員套用 overlay 後,CronJob 每 6 小時只讀取 `/version` 與節點清單,
把粗粒度結果(版本、K8s minor、發行版、架構、節點數區間、整點時間)寫進叢集內的一個 ConfigMap。
叢集不需要對外連線,也不需要新的 secret;Pillars 用客戶原本就授權的交付身分,只能 `get` 這一個 ConfigMap。
刪除 `pillars-usage` namespace 即可退出。
