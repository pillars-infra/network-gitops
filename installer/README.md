# Pillars installer foundation candidate

This experimental Rust engine is independent of service-backend. It embeds the local UI and uses HTTPS Kubernetes discovery and server-side apply directly; it does not execute kubectl, Helm or Python. Python is used only for acceptance.

The only supported profile is the published, SHA256-pinned Cilium foundation candidate. It is an upstream development build, not a GA Cilium release. SSH provisioning, full product installation, arbitrary Helm values, migrations, uninstall, production authentication and multi-user access are not implemented. Keep this local management endpoint bound to loopback. Container development may listen on 0.0.0.0 only with the host port bound to 127.0.0.1.

Build with `cargo build --locked`. Run with `PILLARS_STATE_DIR=/private/checkpoints cargo run --locked`; default listen is 127.0.0.1:17900. Kubernetes credentials must embed the CA and either client certificate/key or bearer token; external exec plugins and file references are intentionally rejected. Credentials stay in memory and are never persisted in receipts.

`POST /v1/plans` accepts `{kubeconfig,inputs}`. Inputs are exactly network.podCIDR, network.serviceCIDR, network.apiServerHost, network.apiServerPort, network.kubeProxyReplacement (false). Bindings are permitted only at declared JSON pointers with matching expectedBase in the pinned bundle. Plans are target-UID bound.

`POST /v1/jobs` accepts `{planID,digest}`. Repeating the same plan returns the existing job. Each resource apply checks ownership and uses force=false; existing foreign resources are rejected. Partial progress remains when a later resource fails. No destructive automatic rollback occurs.

`GET /v1/jobs/{jobID}` reads progress and receipts; `POST /v1/jobs/{jobID}/resume` resumes partial progress. Checkpoints use atomic rename and fsync, with private directory/file modes. After restart, submit identical inputs and credentials to recreate the same digest/target UID; this reattaches persisted jobs before resume. No stored credential recovery is attempted.

`POST /v1/jobs/{jobID}/verify` checks Cilium DaemonSet and operator readiness. Applied, workload ready and consumer traffic acceptance are separate outcomes. This endpoint never claims DNS/HTTP traffic qualification. Native portmap binary, node prerequisites and CIDR compatibility require separate actual target acceptance. Current precheck is limited and does not establish production suitability.

The HTTP endpoint is a local, single-operator candidate with bounded request size; it must not be exposed as an authenticated public service. The restart recovery and receipt model still needs comprehensive failure-injection qualification before production use.
