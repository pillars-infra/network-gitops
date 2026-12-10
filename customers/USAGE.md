# Opt-in usage and native delivery declarations

Reporting is off by default. The native installer can complete installation and
reconcile with the customer's own identity, configuration and artifacts without
RE8CH, GitHub credentials or a reporting connection.

A completed native customer reconcile writes a small `runtimeReceipt` into its
existing private installation record, atomically with the successful recipe
commit. Its version is compiled from the released tag and source revision. It
reports **applied**, not workload readiness or consumer traffic. Failed delivery
and rejected CAS do not refresh the previous successful observation hour. A
ready installation record without this receipt does not prove fresh delivery.

For opted-in customers, the `customer-usage` workflow reads the exact record and
summarizes Kubernetes version and nodes in memory. It runs after delivery and
every six hours. This works equally for an independently installed customer:
Pillars does not need to own their reconcile timer or call service-backend.

| Public field | Example | Excluded |
| --- | --- | --- |
| `pillarsVersion` | `0.1.0-candidate.6+abcdef0` | CI HEAD substituted for installed version |
| `kubernetes.minor` | `1.33` | patch/build |
| `kubernetes.distribution` | `k3s` | node identifiers |
| `platform.provider` | `hcloud` | instance IDs/regions |
| `platform.architectures` | `["amd64"]` | node names |
| `scale.nodes` | `4-10` | exact count |
| `observedHour` | `2026-12-06T18:00Z` | minutes/seconds |
| native `outcome` / `verification` | `applied` / `not_inferred` | readiness or traffic inferred from apply |

Never published: IPs, names, namespaces, labels, resources, recipe bodies,
identity mappings, Secret values, logs, metrics, events or precise event times.
The collector binds an operator-configured installation record UID in memory
and rejects any field outside the public allowlist. Pages validates again.

## Enable independently

1. Configure a **dedicated read-only OIDC identity** for the reporting workflow.
   Do not reuse a delivery identity with resource-write or Secret access. The
   checked-in customer overlays describe the two opted-in customers' subject
   mappings; another customer chooses their own issuer/subject binding.
2. The customer admin applies `customers/access/overlays/<customer>`: only
   `list nodes`, `get /version` and `get` of the exact native installation
   ConfigMap. No list of ConfigMaps, other ConfigMaps, Pods, Secrets, writes or
   impersonation. The workflow tests these denials before collecting anything.
3. In that customer's reporting GitHub environment, configure encrypted environment secrets
   `CUSTOMER_KUBE_API_SERVER`, optional `CUSTOMER_KUBE_API_TLS_NAME`,
   `CUSTOMER_RECORD_UID` and `KUBE_API_CA_PEM`. All bindings/transport values
   are masked in public Actions logs; plain environment variables are not used. The transport
   verifies HTTPS with the supplied CA and uses short-lived GitHub OIDC tokens.
   No vendor GitHub token is placed in the customer's cluster.

Only coarse `runtime.json` and `report.json` are uploaded (seven-day retention).
The public renderer accepts artifacts solely from the main-branch reporting
workflow and rejects mismatched customer declarations. Raw API output stays in
memory and is never printed or written to the artifact.

## Status meaning and opting out

- **Native reconcile applied**: a recent successful native receipt. This does
  not establish all workloads ready, all component images latest or live traffic.
- **Legacy delivery**: the separate Actions replay outcome, including real old
  failures. It is retained as separate evidence and never substituted for the
  native receipt.
- **Usage**: the allowlisted platform summary with the actual native version.
- Missing reports remain **not reporting**; old native receipts become **stale**
  even when the collector runs again. A failed collector never invents new success.

Remove both `pillars-usage-reader` ClusterRole/ClusterRoleBinding and
`pillars-runtime-report-reader` Role/RoleBinding to opt out. Revoke the dedicated
OIDC binding as appropriate. Public freshness expires after the declared window;
artifacts expire after seven days. No reporting agent, new Secret, CronJob or
reporting egress runs in the customer cluster.
