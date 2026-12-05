# Local installer UI

The UI uses the real Rust engine API. All assets are local; there are no CDN,
telemetry, browser storage, cloud login, or Node runtime requirements.

For local QA, run `python3 installer/ui/dev_server.py` and open
`http://127.0.0.1:5198` in local Chrome. The Python process is a development-only
static server and transparent loopback proxy to the real engine on port 17900.
An absent engine returns HTTP 503. It does not simulate plans, jobs or success.

Currently supported: existing-cluster, foundation profile. SSH server bootstrap,
complete product profiles and uninstall are unavailable and visibly disabled.
Kubeconfig stays in page memory until cleared or the page is closed. Job state
is not persisted in browser storage. Clearing the page does not cancel an
already submitted server-side task.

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
from apply completion and consumer traffic acceptance. Full-product installation,
SSH provisioning and browser-driven full install/recovery are not yet accepted.
