# Legacy network writer handoff

The existing protected `static-release.yml` workflow can suspend one accepted
release without changing its resources. Use its exact contract with
`mode=reconcile`, `state_action=suspend`, `execute=true`. Keep dry-run, force and
reset disabled. The workflow verifies the accepted signed bundle, enters the
existing shared writer fence, reads current durable state, and records suspension.

Read back the exact state ConfigMap UID, resourceVersion, accepted/applied bundle
digests and `suspended=true`. Preserve this evidence and the original immutable
bundle before the native adoption step. The suspended executor refuses resource
mutation even for manual publishing and a previously selected replay. The normal
scheduled selector skips this release; other releases continue unchanged.

Suspension does not stop a business controller or transfer ownership. The native
product must independently verify its target and explicit adoption inventory.
Do not suspend releases outside the inventory being transferred.

For a reviewed rollback, first restore the prior object ownership and configuration
through the native product's conditional rollback, then use the same protected
workflow with `state_action=resume`. Resume only records the writer state; it
does not automatically reapply resources. A later explicit reconcile uses the
unchanged accepted bundle. Do not resume a legacy writer while the native owner
is still reconciling the same inventory.
