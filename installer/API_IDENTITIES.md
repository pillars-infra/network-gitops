# Customer component API identities and connections

Use the customer recipe configuration for these commands. Each explicit API
request contains `component` (`fabric`, `among`, or `publicedge`), `namespace`,
`namespaceUid`, `service`, `caSecret`, `tlsSecret`, `authSecret`, and
`publicCaSecret`. PublicEdge also requires `clientTokenSecret`. The namespace
UID comes from the reviewed customer inventory, not a guessed namespace.

CA/TLS/auth/public-CA names must start with the selected `component-api-`.
PublicEdge's separate raw client-token name starts with `publicedge-client-`.
These names cannot alias each other or an Among enrollment/control identity.
The issuer CA stays private in its own Secret. The explicit public-CA Secret
contains only `ca.crt`, so exporting client connections does not read the
issuer or TLS private key.

```sh
pillars-installer api-identities-plan --config customer.json --kubeconfig customer.kubeconfig --state-dir private-state --identity-request-file api-identities.json
pillars-installer api-identities-init --config customer.json --kubeconfig customer.kubeconfig --state-dir private-state --identity-request-file api-identities.json --expect-digest REVIEWED_IDENTITY_DIGEST --approve
```

Planning returns only identity references and commitments. Initialization is
POST-only, coordinated by the native cluster Lease. Existing names require
matching owner, UID and data commitments; nothing is overwritten. If a TLS or
auth creation fails after creating a CA, replan and approve the new digest.
The new plan retains that exact CA and continues missing identities.

Add the returned public-CA/token Secret UIDs and key names to the desired
recipe's `existingSecretRefs`, then reconcile the new API resources through
the ordinary customer installer. Keep issuer and TLS private keys out of
customer recipe documents and exported client files.

```sh
pillars-installer export-connections --config customer.json --kubeconfig customer.kubeconfig --state-dir private-state --identity-request-file api-identities.json --output-dir NEW_PRIVATE_DIRECTORY --endpoint edgectl=https://EXPLICIT_ORIGIN --endpoint fabricctl=https://EXPLICIT_ORIGIN --endpoint among=https://EXPLICIT_ORIGIN
```

Export validates the target, product record, namespace UID, Secret owner/UID,
and recipe references. Each CLI receives its own public CA and client token
in new files with mode 0600 inside a new mode-0700 directory. Existing output
is refused. The receipt contains private file paths, command arguments, UIDs
and public CA fingerprints, never client tokens or private keys. Endpoints
must be explicit HTTPS origins. Export does not claim external reachability;
run the printed CLI status command against the installed API to verify it.
