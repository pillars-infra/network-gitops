# Customer network product package

`operations/customer/network_product.py` builds a private, deterministic offline
chart/runtime package and provides one command entry point for initial delivery
and daily product CLIs. It does not contact service-backend or RE8CH. The package
is customer configuration, not a universal production preset; among-clusters,
AdvFab and PublicEdge retain their own versioned interfaces and qualification.

## Install in one command

For an existing customer cluster, the caller can authorize preparation and
installation in the same invocation. `--apply` is the explicit authorization;
there is no interactive confirmation or manually copied plan digest. All
existing target UID, artifact digest, Secret, ownership and bootstrap guards
remain in the underlying driver.

```sh
./network-product install --driver helm --config ./customer.yaml \
  --kubeconfig /private/customer/kubeconfig --context customer \
  --directory /private/evidence/initial-install --bootstrap --apply
```

The command saves `plan.json`, `installation.json` (input and accepted-plan
fingerprints) and `receipt.json` in a mode-0700 evidence directory before
returning. Omit `--apply`, or use `--preview`, to prepare only. Repeating identical
inputs in the same directory replays its exact saved plan; native Helm replay
does not create a new release revision or rerun hooks. Changed configuration,
driver or context requires a new directory, retaining the old evidence for
maintenance. The target cluster is revalidated on every apply. Never use this
entry point as a second writer for RE8CH production objects.

The directory has an exclusive operation lock to reject concurrent invocations.
If a process is killed without cleanup, inspect the private receipt/target state
before manually removing its `.install-lock`. A failure may leave partial
resources; `--apply` is not a transactional rollback guarantee. If first-time
preparation fails before its state record is complete, keep that failed run and
use a fresh directory after correcting inputs. Bootstrap and functional checks
remain product-specific; this does not install an OS, K3s, toolchain or images.

## Build once, install with the customer's identity

The build environment needs Python 3.10+, PyYAML 6.0.3 and Helm. Use the reviewed
customer configuration described in [customer-installation.md](customer-installation.md),
with digest-pinned chart and image artifacts and existing Secret references.
Keep this package private: values can contain private topology. Do not include
credentials, invitation values, kubeconfigs or private keys in chart values.

```sh
python operations/customer/network_product.py pack \
  --config /private/customer/network.yaml --output /private/customer/network.tgz
```

Optionally vendor separately reviewed Python product CLIs in that same package:

```sh
python operations/customer/network_product.py pack \
  --config /private/customer/network.yaml --output /private/customer/network.tgz \
  --tool amongctl=<accepted-binary-sha256>=/private/bin/amongctl \
  --tool fabricctl=<accepted-binary-sha256>=/private/bin/fabricctl \
  --tool edgectl=<accepted-binary-sha256>=/private/bin/edgectl
```

Each supplied binary or reference script must match the caller's accepted SHA-256; unsupported names,
duplicates and changed bytes reject. Scripts are versioned independently of the
installer. Review their source and test the selected versions together; a hash
pins bytes without granting provenance or product qualification.

The package vendors verified chart bytes and the exact customer installer source;
OCI access occurs only during packing. Its `.sha256` sidecar identifies the whole
archive. Verify that checksum against an independently trusted signature or CI
artifact record before extracting. Internal checksums detect accidental changes;
they do not authenticate a manifest that an attacker can replace. Package output
and the checksum sidecar are mode 0600. No download-and-execute shell pipeline is
used.

Transport the archive through customer artifact storage, verify it, and extract
into a private directory. Python 3.10+, PyYAML 6.0.3, Helm and kubectl must already
be installed from the customer's pinned toolchain. For air-gapped sites, supply
those dependencies and container images through the customer's reviewed offline
wheelhouse/tool/image mirror; the package does not silently fetch dependencies.
`requirements.txt` pins PyYAML, but does not vendor a wheel or pin the operating
system binaries. Set `NETWORK_PRODUCT_PYTHON` to the intended virtualenv Python.

```sh
export NETWORK_PRODUCT_PYTHON=/private/toolchain/bin/python
./network-product doctor
./network-product prepare --driver helm \
  --config ./customer.yaml --kubeconfig /private/customer/kubeconfig \
  --context customer --plan /private/evidence/install-plan.json
```

`doctor` validates packaged file digests and local tool availability without
contacting a cluster. Pin and review the tool versions it reports. `prepare`
reads the explicitly selected target identity and produces the private plan and
its digest using the existing driver. It does not authorize installation. Review
product prerequisites, API admission, migrations and the plan before accepting
that digest. The explicit two-step workflow remains available for independently reviewed
plans. One command performs that authorized delivery:

```sh
./network-product apply --driver helm \
  --kubeconfig /private/customer/kubeconfig --context customer \
  --plan /private/evidence/install-plan.json --digest sha256:<accepted-plan-digest> \
  --receipt /private/evidence/install-receipt.json --bootstrap
```

Use `--bootstrap` only when the reviewed inventory needs it. This flag permits
reviewed bootstrap objects; it does not invent a missing namespace. Create a
customer-owned namespace through an explicit reviewed step, or include its
Namespace object in the authorized chart inventory. Existing identity,
namespace, ownership and Helm revision fences remain enforced. SSA and native
Helm differ in restoration/replay behavior; see the driver documentation.
Missing prerequisites or a failing later stage may leave partial delivery.
There is no automatic rollback, pruning, ownership adoption or credential grant.
The installer never creates credentials or grants itself administrator access;
`install --apply` uses only the caller-selected existing Kubernetes identity.

## Daily operations

Repeated configuration adjustments belong in the product CLI rather than an
installation/chart edit. The unified entry point forwards arguments unchanged;
product CLIs retain their own authorization, UID fences and read/write semantics:

```sh
./network-product among --kubeconfig /private/customer/kubeconfig --context customer --namespace default status
./network-product fabricctl --help
./network-product edgectl --help
./network-product edge --kubeconfig /private/customer/kubeconfig --context customer \
  --namespace public-edge-system --deployment public-edge-manager-cli -- status
```

`among`, `fabricctl`, and `edgectl` prefer digest-checked native binaries explicitly
included with `--tool`. `advfab` remains an alias for `fabricctl`. The package
manifest records native Linux amd64 targeting and dynamic-libc compatibility
limitations. A mismatched host platform fails explicitly; it does not silently
select a Python fallback. Current native candidates were tested on Ubuntu 26.04;
matching `kubectl` remains required. The package/install entry itself still uses
Python and PyYAML; the three daily-operation binaries do not.

Without bundled tools, selectors use reviewed executables on PATH (`fabricctl`
may fall back to the legacy `advfab` name). Old approved monolithic Python tools
remain supported as reference packages; the new thin `advfab.py` compatibility
wrapper cannot be vendored alone. Vendor the primary `fabricctl` instead.
Duplicate canonical/alias vendoring is rejected. Bundled code must be present in
the hash manifest before execution; an unlisted file cannot shadow the reviewed
entry. `doctor` reports the resolved runtime source without contacting a cluster.

Use `network-product edgectl` for the native PublicEdge owner CLI. The existing
`edge` command is a legacy explicit-Deployment compatibility path executing the
in-cluster Python module with that Deployment's service account. It is retained
for released images and does not describe the native binary's auth model.
A Deployment may have multiple containers;
qualify its default CLI container before use. Installation, product migrations
and daily state mutations remain independently reviewable operations.

## Maintenance evidence and regression

Keep each test run in a customer-owned private directory with: reviewed plan,
delivery receipt and diagnostics; product/chart/image/tool versions; target
identity fingerprints; pre/post state; exact CLI operation; positive/negative
functional probes; restoration result; and known limits. Keep credentials in
their existing Secret stores, not in that directory. Retain failed attempts as
well as successes. A delivery receipt alone never means functional acceptance.

```sh
./network-product evidence --directory /private/evidence/run \
  --output /private/evidence/run-index.json
```

The index contains relative filenames, byte sizes and SHA-256 hashes only. It
refuses symlinks and self-indexing, is mode 0600, and leaves
`functionalVerification=unverified`. It neither copies raw files nor declares a
test passed. Store both index and source artifacts durably in customer storage;
a local temporary directory is not a backup. Public maintenance material must
be separately sanitized under the repository privacy contract.

Regression entry points:

```sh
python -m pytest -q tests/test_network_product_package.py
NETWORK_CUSTOMER_TEST_KUBECONFIG=/private/kind.yaml \
NETWORK_CUSTOMER_TEST_CONTEXT=kind-network-package \
python -m pytest -q tests/test_network_product_package.py
```

The opt-in tests use an explicitly selected disposable kind cluster to install
from the extracted package through both SSA and native Helm, exercise single-call
`install --apply` and non-mutating preview, replay accepted plans without a new
Helm revision, verify stable Service UID and consume real HTTP. Distribution tests cover byte reproducibility, rejected
chart/runtime tampering, private output, evidence boundaries and explicit daily
CLI forwarding. These tests qualify packaging, not product-specific production
networking or CLI business semantics.

For maintenance, also run `tests/test_customer_product_lifecycle.py` with the
same explicit disposable connection. It upgrades an extracted package to a new
chart version, restores the original version with a freshly reviewed plan,
rejects the stale initial plan, verifies current-plan replay, and consumes HTTP
after a workload restart. It checks stable Service and customer identity Secret
UIDs and retention of a daily runtime edit. This is a generic conformance chart;
complete AmongCluster, Fabric and PublicEdge migrations require their own
product acceptance tests.

Runtime state retention depends on the chart's contract. This native Helm test
uses live `lookup` and `helm.sh/resource-policy: keep`; offline SSA rendering
does not provide equivalent live lookup behavior. Uninstallation is an explicit
native `helm uninstall` operation, not a `network-product uninstall` command.
The test verifies workload removal and retention of the customer namespace,
external identity Secret and keep-marked runtime ConfigMap before cleaning up
its own disposable namespace. There is no automatic rollback or zero-downtime
guarantee.
