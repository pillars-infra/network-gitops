The installer candidate workflow uses native Linux amd64 and arm64 runners. Both
static Rust binaries and both runtime images come from the exact tagged source.
Python and Docker are release-builder tools; customer execution needs neither
Python, Helm nor kubectl. Download bootstrap needs curl, sha256sum, awk and tar.

Only `installer-v*` tags publish prereleases. The job publishes per-platform
static binaries, merged digest-pinned installer/task images, a complete profile
catalog, OpenAPI, SHA256SUMS, build provenance and a release-specific INSTALL.txt.
The latter contains the exact bootstrap and manifest hashes and a one-line
command. Verify provenance (`gh attestation verify`) or obtain the hashes from a
trusted release channel before execution. Do not copy hashes from an untrusted
mirror alongside a modified script.

Bootstrap refuses an existing destination, requires a fixed release and trusted
SHA256SUMS digest, checks every downloaded archive, and configures the Rust
engine with the downloaded catalog and its hash. The caller must supply its own
kubeconfig, configuration, state directory and `--approve`. The configuration
selects management or edge; explicit foundation configuration remains foundation
only. There is no fallback when the complete catalog is missing or local-only.

Images must be anonymously pullable before announcing public installation.
Registry publication alone does not prove that, and offline image archives are
not silently imported. Real full-profile, browser and consumer test evidence
remains separate from build/CI success. API endpoint exposure, export-connections,
SSH provisioning and cross-cluster business traffic retain their own scopes.

The committed catalog-source contains the public candidate template and nine
bundles generated from fixed, verified component sources. Offline catalog/hash
checks have passed. The workflow must bind the same-source published task digest,
publish the independent bundle assets, and complete a fresh installation against
that final public tuple before public one-line installation is accepted. Local
management/edge and retained-uninstall/recovery tests do not replace this check.
A missing or local-only complete catalog fails rather than substituting the
foundation profile. No tag is created by these source changes.
