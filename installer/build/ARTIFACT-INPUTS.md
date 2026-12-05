# Owner artifact inputs for network composition

Component repositories already build and publish their own native APIs, CLI,
OpenAPI/Scalar assets, images and Helm charts. Network does not rebuild or mirror
those binaries/charts. Network owns the installer/task and composed SSA profiles,
including its bindings, retention policy, dependency order and readiness tasks.

For public profile composition use fetch_component_charts.py with the committed
component-charts.lock.json. It anonymously verifies each fixed owner release
manifest, source commit and chart-tgz SHA, rejects unsafe tar entries, and emits
an extracted-tree provenance receipt. Pass that receipt via --artifact-inputs to
render_profiles.py. Public mode now refuses a plain source checkout; local mode
still permits one for development. The composer checks the extracted tree did
not change before rendering integration resources.

No product tag, original component manifest, installer candidate1 catalog or
publicly shipped tuple is rewritten by this change. The existing candidate1
catalog is historical output; future regeneration uses this input chain. Helm
remains a build-time composition tool, not a customer runtime dependency.
