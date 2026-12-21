# PublicEdge service publication preview

Run `python3 operations/customers/plan_publicedge.py service.json binding.json`.
The first input is the observed Kubernetes v1 Service. Without the
`networking.re8ch.com/visibility: public` annotation, an internal service
returns JSON null. Multiple ports require `networking.re8ch.com/public-port`
to select a named HTTP or HTTPS port. The optional
`networking.re8ch.com/probe-path` defaults to `/healthz`.

The caller must supply a separate trusted policy snapshot for the selected
cluster. Its `service` object pins namespace, name, uid and resourceVersion.
Other required fields are port, appProtocol, domain, backend, class, probePaths,
expiresAt (offset timestamp) and target (PublicEdge uid and revision).
A backend must already route to the selected port. The binding is an input
contract for this local preview, not a grant or a resource created by the tool.

The output is a service.register request for the native PublicEdge
[POST /v1/plans](https://github.com/pillars-infra/public-edge-manager/blob/main/api/openapi.json).
The preview makes no network calls and does not submit an operation. A
trusted consumer must recheck identity, DNS ownership, backend and access
policy before delivery. Changing visibility to internal does not remove an
existing public route. Follow the separate removal workflow for that case.
