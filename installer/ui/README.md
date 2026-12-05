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

Local Chrome against the live Rust engine has verified foundation plan creation,
explicit approval, configuration invalidation, credential clearing, invalid
credential errors and persisted job readback. Workload verification is separate
from apply completion and consumer traffic acceptance. Full-product installation,
SSH provisioning and browser-driven full install/recovery are not yet accepted.
