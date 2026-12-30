# BiziOps product login on the RE8CH installation

This optional chart runs the product HTTP adapter from BiziOps identity-gitops
(functions/site-sign-in/Dockerfile.product). The tenant owns the product
hostname and client registration in site.json. The issuer owns upstream
selection. Changing a hosting cluster does not change the issuer.

No cluster writer or ingress is enabled by this chart. Use a reviewed product
namespace and an immutable image digest. Provision an independent 32-byte
base64url AUTH_COOKIE_KEY in the same namespace, referenced by cookieSecret.
The issuer and sibling products must never share that key. Use the existing
key for the same product during a rolling upgrade. The Service expects HTTPS
termination at the trusted ingress and the exact external Host header.

Before switching, verify issuer metadata, keys, registered client and exact
callback, login, logout and a real delegated operation. Use one active owner
for /auth/* at a time. The Node adapter handles only /auth/* and /ready.
For storage, retain the same-host edge forwarder and matching session key for
/api/space/* until a native replacement has been validated. Preserve the
external authorization check for workload inputs. This chart does not modify
cluster administration, registry, mail, or deployment identities.

To roll back, restore the previous product routes and site settings together.
Existing issuer-specific sessions require sign-in again.
