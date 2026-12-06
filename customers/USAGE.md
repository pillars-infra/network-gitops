# Declared usage report · 使用情況聲明

Pillars asks opted-in customers for a small usage report so we can see which
versions, platforms and cluster sizes are in use and prioritise work. It is
**off by default**, contains only the fields below, and is produced **at
lifecycle events** (each delivery or reconcile, and later each installation)
instead of by an agent running in your cluster.

| Field | Example | Not reported |
| --- | --- | --- |
| `pillarsVersion` | `main+5964a8c` (delivered revision) or installer version | |
| `kubernetes.minor` | `1.33` | patch level, build |
| `kubernetes.distribution` | `k3s`, `rke2`, `eks`, `gke`, `aks`, `other` | |
| `platform.provider` | `hcloud` (providerID scheme only) | instance IDs, regions |
| `platform.architectures` | `["amd64"]` | |
| `scale.nodes` | `4-10` (bucket) | exact count |
| `observedHour` | `2026-12-06T18:00Z` | minutes, seconds |

Never reported: node names, IPs, labels, namespaces, workloads, Secrets,
events, logs or metrics. [`usage_report.py`](usage_report.py) rejects any
other field and Pages re-validates before publishing.

## Managed customers (Pillars delivers through GitHub Actions)

```
networking-reconcile / static-release  ──completed──▶  customer-usage workflow
                                                        existing OIDC identity
                                                        can-i: list nodes, get /version only
                                                        summarize in memory → artifact (7d)
                                                     ──▶ pages → shields usage badge
```

* **Nothing runs in your cluster**: no CronJob, no image, no ConfigMap, no egress,
  no new secret.
* **One opt-in grant**, applied once by your cluster admin:
  `kubectl apply -k customers/access/overlays/<customer>` creates ClusterRole
  `pillars-usage-reader` (`list nodes`, `get /version`) bound to the delivery
  identity you already trust. Before reading, the workflow proves it still
  cannot read Secrets, list Pods, patch nodes or impersonate.
* **Raw API responses stay in the runner's memory**; only the summary is
  printed to the job summary, which is exactly what becomes public.
* **Opt out**: `kubectl delete clusterrole,clusterrolebinding pillars-usage-reader`.
  The badge turns `stale` after 24 hours and `not reporting` when the last
  artifact expires (7 days).

## Independent installations (planned)

The installer will post the same JSON as a webhook after `install`, upgrade and
reconcile when the operator enables it. The receiving endpoint and how it
authenticates installations are not decided yet; until then independent
installations report nothing.

---

**中文摘要**:預設關閉。資料只在生命週期事件時產生(每次交付/reconcile,之後也包括安裝),叢集內不跑任何 CronJob 或 agent。
受管客戶由叢集管理員套用一次 `customers/access/overlays/<客戶>`,讓既有交付身分只能 `list nodes` 與讀 `/version`;
workflow 在記憶體內粗化成上表欄位後才輸出,原始資料不落地。刪除 `pillars-usage-reader` ClusterRole/Binding 即可退出。
