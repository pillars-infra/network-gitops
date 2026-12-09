# Asynchronous customer delivery

`install-start` submits a customer operation without holding an HTTP connection
open for its reconciliation. The same Rust binary starts an independent native
worker; its existing state claim, cluster lease, plan digest and checkpoints
remain the write authority.

```sh
pillars-installer install-start --config customer.json --state-dir state \
  --request-id UUID --approve --expect-digest REVIEWED_HEX_SHA256 \
  --credential-stdin --timeout 1800 < flattened-kubeconfig.yaml
pillars-installer job-status --state-dir state --job-ref UUID
```

The submitting client supplies a canonical UUID. stdout is one JSON object with
`jobRef` and initially `status: submitted`. Submission is not delivery success.
Reuse that UUID when retrying a lost response. A UUID is permanently bound to
its configuration hash and reviewed digest; a changed binding is rejected.
An existing request never starts a second worker. Status is readable from any
process sharing this private state volume, without credentials or a writer claim.
It exposes the native job ID, checkpoint status/progress and verification fields
when available. `executionLiveness: not_inferred` explicitly distinguishes the
persisted checkpoint from proof that a worker is still alive.

Credentials cross only a local stdin pipe and are read into worker memory; they
are not copied into the request directory. `--kubeconfig FILE` is also supported
for local operators. The client must not log stdin. Configuration contains local
artifact references, never inline credentials. Native request metadata, receipts
and private worker logs live under `state/.requests/UUID/`; this directory is
separate from the engine's existing job files. `--receipt` is intentionally not
accepted by these two commands: the native request owns its receipt location.

A stopped worker records `interrupted` when possible. A hard crash can leave an
old checkpoint and exclusive claim. Status does not infer remote PID liveness,
steal claims, retry writes or resume work. An operator must first establish that
all writers have stopped, inspect the retained native checkpoint, then use the
existing identical-input recovery procedure. This is durable submission and
observation, not an automatically recovering distributed scheduler.
