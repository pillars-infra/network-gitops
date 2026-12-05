# Proposed unified bootstrap engine

Status: **design only; no engine or installation endpoints are implemented here**.
This draft is read-only. It does not install or reinstall K3s on the experimental
hosts, change their identities, destroy experiments, or provision paid machines.

## Current verified boundary

The existing customer package takes an existing Kubernetes cluster, an explicit
configuration and a reviewed chart/archive digest. Independent acceptance covers
prepare/apply, replay and a native-Helm fixture lifecycle with configuration and
external identity preservation. That fixture is not the entire infrastructure
stack and does not establish a bare-metal one-command installer. The independent
product HTTP APIs are separate candidates, not an existing bootstrap service.

## Concrete gaps

| Area | Existing evidence | Still required |
| --- | --- | --- |
| Existing cluster | Explicit target/config, immutable chart inputs, guarded apply | One reviewed full-product profile and dependency DAG |
| Host readiness | Manual experiments | Kernel/cgroup/architecture/NIC/MTU/CIDR/port/firewall and reachability inventory |
| Kubernetes bootstrap | Existing independent clusters | Native provisioning adapter, join/certificate policy, upgrade policy and foreign-install refusal |
| Product order | Individually exercised components | CNI readiness, product API bootstrap, Among trust confirmations, PublicEdge/DNS/egress prerequisites |
| Identity | Preserved customer secrets and independent trust roots | First-create ownership, enrollment and rotation policy; explicit adoption contract |
| Distribution | Chart/image digest concepts and candidate packages | Published signed bundle manifest, supported OS/architectures, offline dependency closure |
| HTTPS/auth | Candidate API endpoint/token/CA configuration | Customer certificate/SAN validation, product auth bootstrap and projected scoped service identities |
| Resumability | Per-install plans/receipts | Durable multi-phase jobs, node/profile checkpoints and cross-cluster recovery semantics |
| Web onboarding | No SSH installation worker supplied | Same engine API, isolated credentials/worker and truthful progress/recovery UX |
| Removal | Explicit native Helm contract tested | Product-specific safe removal; no automatic identity deletion or generic rollback claim |

## One engine, three adapters

Use a Rust job engine shared by the CLI and an optional web service. Products
remain separate deployments and APIs. The engine consumes a pinned profile and
emits a signed/reviewed plan; per-phase adapters perform only declared work.

1. `existing_kubernetes` is the first delivery. A native Kubernetes client reads
   the customer's explicit administrative identity during bootstrap; daily
   product clients subsequently use only product HTTPS APIs and product identity.
   No kubectl subprocess is required. Initially support one full existing-cluster
   profile; an API cannot imply that unsupported products were installed.
2. `ssh_bootstrap` is a later profile. Bind each host to a reviewed SSH host-key
   fingerprint and an expiring credential reference. The worker holds credentials
   only for its job; plans/receipts do not contain passwords, private keys or
   certificates. A UI cannot itself run raw SSH: it submits to this same isolated
   worker and engine. A server IP plus certificate is insufficient if OS access,
   host trust, network design or domain delegation is absent.
3. `outbound_enroll` is a later profile. An operator runs a pinned, verified
   enrollment command locally; the agent initiates authenticated outbound HTTPS
   with a one-use short-lived challenge and mTLS. It uses the same plan and phase
   contracts. It does not create an obligatory RE8CH account or service-backend.

Proposed CLI names below are **not implemented commands**:

```text
networkctl bootstrap plan --profile existing-cluster/full --access-ref owner
networkctl bootstrap execute --plan plan.json --digest <accepted digest>
networkctl bootstrap resume --job <job ID>
```

The web flow collects target/access references and network choices, shows the
same plan, and executes the same job ID. It must not become a second script path.
An eventual one-line install wraps this explicit reviewed profile; it cannot hide
missing privileges, network settings, certificates or DNS delegation.

## Profiles and phase DAG

The initial profile is `existing-cluster/full`. Its manifest names the exact
product components, chart/image digests, optional capabilities, prerequisites and
verification probes. Pins are validated before any mutation. A profile requiring
unpublished candidate artifacts is not advertised as a released installer.

```text
inventory -> validate-target-and-identity -> validate-artifacts-and-config
  -> prepare-product-plans -> apply-cni-if-selected -> verify-cni
  -> bootstrap-product-api-identities -> apply-product-services
  -> establish-explicit-peering-confirmations -> verify-product-consumers
  -> export-receipts
```

Products can execute in parallel only when the DAG permits independent work.
Public edge/DNS depends on actual address/port reachability and delegated domains;
Among depends on distinct cluster identities and explicit peer confirmation.
AdvFab observe-only evidence does not become a routing-write capability.

The later bare-metal profile inserts host preflight, reviewed OS preparation,
runtime installation and node enrollment before the same product phases.
The later outbound-enroll profile changes the transport, not the product DAG.

## Safety and persistence contract

Inventory is read-only. Preview stores `planDigest`, artifact manifest digest,
profile version, target fingerprints and protected identity UIDs. A job cannot
silently change adapter, host, cluster UID or artifact version on resume.

Any detected existing K3s/Kubernetes installation without a matching explicitly
accepted cluster/identity fingerprint is **foreign**. Default behavior is to
refuse installation, replacement, join or cleanup. Adoption requires a distinct
reviewed contract; it is not an `--ignore-existing` escape hatch. A matching
existing cluster skips runtime installation and enters the existing-cluster DAG.

Identity/trust secrets, external credentials and adopted namespaces are protected
resources. Jobs record their UIDs, compare them before each relevant phase and
verify them after upgrade/recovery. They never regenerate or delete them during a
retry, fallback or uninstall. Native Helm keep/lookup behavior remains a specific
chart contract; an offline SSA render is not assumed equivalent.

Every phase has a deterministic idempotency key derived from job, target and
phase intent. Checkpoint receipts separate desired intent, provider delivery,
controller observation and consumer verification. Partial failures stop dependent
phases and retain evidence. Resume probes real state before doing work; it cannot
trust a success flag alone. Resource UID/RV guards and immutable artifact pins
remain active. Cross-resource installation is not an atomic transaction.

Automatic destructive rollback is excluded. Recovery is a fresh plan against the
same protected identities. Redacted shareable summaries and mode-0600 raw customer
receipts are separate artifacts. Secrets live behind credential references and
are never serialized in a plan, receipt, HTTP query string or job log.

## Delivery and acceptance gates

1. Implement the read-only planner and schema checks first. Unit fixtures must
   reject foreign K3s, changed target UID, unpinned artifacts, missing dependency
   phases and credentials embedded in a plan. No host installation is authorized
   by this document.
2. Implement `existing-cluster/full` on a new disposable target: fresh install,
   native API daily operations, configuration-preserving upgrade, process restart,
   interruption/resume, restoration and explicit product removal boundaries.
3. Build the optional UI on the same API and validate it in local Chrome through
   the real operations, cleared values, combination errors and recovery states.
4. Only then evaluate a new authorized disposable bare-metal target and outbound
   enrollment. Existing experimental hosts remain read-only for this draft.

## MCP entry point

An MCP adapter is a peer of the CLI and web UI, forwarding the same authenticated
Job/Plan/Receipt API. It is not a second SSH runner or remote-execution engine.
Read-only planning and status can be MCP tools; execution still requires the
accepted plan digest, idempotency and identity safeguards of the shared engine.
MCP transport does not bypass profile prerequisites or create an installation
capability that the engine has not implemented.

Scalar's hosted MCP integration may be offered as an optional client integration.
The independent product does not require an external Scalar account, hosted MCP,
or RE8CH service-backend. Customer-hosted CLI, web or MCP clients consume the same
product API contract. This paragraph specifies a proposed interface only; no MCP
server, tools, hosted connection or remote executor is implemented by this PR.
