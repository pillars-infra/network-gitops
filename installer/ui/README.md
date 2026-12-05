# Local installer UI

The UI uses the real Rust engine API. All assets are local; there are no CDN,
telemetry, browser storage, cloud login, or Node runtime requirements.

For local QA, run `python3 installer/ui/dev_server.py` and open
`http://127.0.0.1:5198` in local Chrome. The Python process is a development-only
static server and transparent loopback proxy to the real engine on port 17900.
An absent engine returns HTTP 503. It does not simulate plans, jobs or success.

The engine's capabilities determine available profiles. Profiles marked
unavailable, unknown legacy profiles, and unsupported settings schemas stay
disabled. Flat string and enum settings are rendered from the actual schema;
locally built artifacts are labeled `local-only`, without a public release claim.
Foundation installation and complete management upgrades have actual acceptance
against the real engine. Complete-profile acceptance uses real bundles and
consumer receipts, without synthetic capabilities. SSH bootstrap remains visibly
disabled; this installer API exposes no uninstall action.
Kubeconfig stays in page memory until cleared or the page is closed. Job state
is not persisted in browser storage. Clearing the page does not cancel an
already submitted server-side task.

The node table shows only real facts returned by the target API in the plan.
No editable control overrides a Node UID, IP, Pod CIDR, readiness or reported
inventory completeness. Missing facts remain explicitly unavailable.

Profiles declaring `requiresEnrollment` require a private JSON file from the
customer's management service. Only its six declared fields are accepted, with a
64 KiB bound; private-key PEMs, malformed JSON and unknown fields are rejected
before any plan request. File contents remain in JavaScript memory and are never
rendered, logged or written to browser storage. Clearing credentials, switching
profiles, and stale file-read completion cannot resurrect cleared material.

The engine permits only explicitly configured loopback UI origins and Host
headers. A same-origin JSON handshake with a custom client header obtains an
in-memory session, and every `/v1` operation needs its session header. No cookie,
URL token or browser storage is used. Arbitrary websites, forms and rebinding
hostnames cannot bootstrap that session or submit unauthenticated operations.
The engine must remain bound to loopback (for a development container, publish
its port on `127.0.0.1`). This boundary does not restrict another process running
as the same OS user. Sessions expire after eight hours or an engine restart.
For the development proxy, explicitly include `http://127.0.0.1:5198` in the
engine's `PILLARS_UI_ORIGINS`; production embedded UI needs no proxy origin.
Changing configuration or clearing an unused plan calls the engine's DELETE
operation to release its credentials; a failed release is reported in the UI.

Local Chrome against the live Rust engine has verified foundation plan creation,
explicit approval, configuration invalidation, credential clearing, invalid
credential errors and persisted job readback. Workload verification is separate
from apply completion and consumer traffic acceptance. Real management upgrades
have also checked typed NodePort settings, all 98 task steps, consumer evidence,
identity retention, non-default Fabric settings and retention of a configured
PublicEdge service. Consumer scopes exclude unverified business traffic, public
delegation and cross-cluster QUIC. The edge GUI has verified actual private-file
import, target-specific plan, approval gating and clearing; edge apply was
separately exercised by the CLI, not repeated through the GUI. SSH provisioning
is not accepted.
