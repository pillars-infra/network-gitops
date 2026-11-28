# DNS authority admission and recovery

Authoritative DNS admission uses the existing controller’s bounded public SOA
checks for every declared child zone over both UDP and TCP, requiring two of
three replies per transport. A record availability belongs to ServiceEndpoint
and must not retire the authority needed to recover an application.

External measurement may publish independent sanitized telemetry, but its quota,
resolver and publication path never gate DNS admission. PublicEdge scheduling
does not depend on an observation label, and private placement or backend
bindings remain outside public evidence.

The existing chart exposes all necessary configuration. No new product image
is needed. After application, read the parent NS delegation and authoritative
NS/SOA, run the five-region UDP/TCP matrix, and verify actual Admin plugin
operations. A successful Actions apply alone does not satisfy acceptance.
