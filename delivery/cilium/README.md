# Standalone Cilium component candidate

This component renders an immutable, already accepted upstream development chart for a customer-owned cluster. It requires no service-backend and the installed customer runtime does not invoke Helm or kubectl. The native installer consumes `cilium.bundle.json` through its digest-locked component model.

Inputs preserve the accepted chart SHA2565eea9d46a5afb92d5ce8b6456b8288b39159fbfd4c4b71efc8a44116105a6147 and immutable cilium-ci/operator-generic-ci image digests. This is not a Cilium GA claim. Kube-proxy coexistence remains false replacement; portmap chaining requires an executable native portmap CNI plugin on each node. No missing plugin is silently ignored.

Build with a pinned Helm binary and PyYAML: `python3 delivery/cilium/render.py --output dist/cilium`. The renderer records the actual Helm version/binary digest, source commit, chart digest, runtime images and output digest. Reviewed bindings change only pod CIDR, API endpoint env values, replacement mode and service-CIDR traceability metadata. Health-probe loopback addresses are never replaced by the API-server address. serviceCIDR itself is a target precheck, not a fabricated Cilium runtime setting.

A clean installation and safe upgrade require the installer's explicit cluster identity/adoption checks and actual observed networking health. This release asset alone is not an operating-system bootstrap or a full infrastructure installation.

[operator/](operator/README.md) holds a patched operator build for clusters that use Gateway API. This component keeps the upstream image, because it leaves Gateway API off.
