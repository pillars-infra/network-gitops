# Local installation commands

The CLI calls the same Rust engine as the embedded interface. It does not need a running management HTTP service, kubectl, Helm, or Python. Supported profiles and the pinned artifacts are determined by the engine; this command does not turn an experimental profile into a released product.

Inspect an installation without applying resources:

```sh
pillars-installer plan --kubeconfig ./customer.kubeconfig --config ./installation.json --state-dir ./private-state
```

Approve and execute, then wait for workload readiness:

```sh
pillars-installer install --kubeconfig ./customer.kubeconfig --config ./installation.json --state-dir ./private-state --receipt ./installation.receipt.json --approve --timeout 600
```

The configuration is JSON with the engine's `inputs`, and supported profile settings. Keep Kubernetes credentials in the kubeconfig file, not in configuration. External credential plugins and insecure TLS are unsupported. Use the cluster's own CA and identity.

Planning prints the target identity, digest and resource count. Pass `--expect-digest SHA256` when installing to require the exact previously reviewed plan; a mismatch fails before any resources are applied. Installation prints the plan followed by the verified job. A successful exit establishes workload readiness; it does not establish customer DNS, HTTP, cross-cluster traffic, or recovery acceptance. Those require consumer tests.

The receipt is atomically replaced with mode 0600 and synced to disk. Its parent directory must already exist. Credentials remain in process memory and are not written into the receipt. Protect the state directory and receipts as customer operational records.

On timeout or failure, partial resources remain. Repeat with the same kubeconfig, configuration and state directory to replan and recover the existing checkpoint. Do not delete the state directory to bypass an ownership or target-identity error. No automatic destructive rollback or uninstall is implied.

The state directory permits one writer using an atomic `.writer-claim` directory. A normal process exit releases its own claim. An abrupt kill can leave it behind: first verify that every installer using that directory has stopped, then remove only the stale `.writer-claim` directory before recovering from the retained checkpoints. PID-based automatic recovery is deliberately unsupported because different containers can have the same PID. A different state directory does not establish exclusive cluster ownership; that needs the engine's cluster-level coordination.

Export customer CLI connection files after a full profile installation:

```sh
pillars-installer export-connections --kubeconfig ./customer.kubeconfig --config ./installation.json --state-dir ./private-export-state --output-dir ./private-connections --endpoint edgectl=https://EDGE_API_HOST:PORT --endpoint fabricctl=https://FABRIC_API_HOST:PORT --endpoint among=https://AMONG_API_HOST:PORT
```

Select reachable HTTPS origins whose certificates match those names. Service DNS endpoints work only where cluster DNS and routing are available. Export does not publish a Service or establish external reachability. It reads only the product tokens and public CA for the installation; it does not export the cluster kubeconfig, CA private key or Hub administrator token. The destination must be new, and all connection files are private. Use the returned argument arrays for the matching native clients. Keep exported credentials out of logs, release assets and test archives.
