The candidate workflow uses native Linux amd64 and arm64 runners. Three static
Rust programs (`pillars-installer`, `pillars-task`, `pillars-adoption`) and the
installer/task runtime images come from the same tagged source. The shared
BuildKit stage builds the binaries once per architecture and reuses them for
archives and images. Python and Docker are release-builder tools, not native
runtime dependencies. Download bootstrap needs curl, sha256sum, awk and tar.

Only `installer-v*` tags publish prereleases. Assets include six native archives,
digest-pinned multiarch images, the complete profile catalog, OpenAPI, checksums,
provenance, release metadata and release-specific `INSTALL.txt`. Release metadata
checks each archive's exact program/license members and ELF architecture and
records every native archive hash. It binds the catalog release ID, bundle URLs,
same-source task image and source commitments to this exact release. Existing
candidate tags and released bytes must remain immutable.

Obtain the bootstrap and manifest hashes through a trusted release channel or
verify their provenance before execution. Do not trust hashes copied alongside
modified assets from an untrusted mirror. The manifest excludes itself and
`INSTALL.txt` to avoid circular hashes; both are separately attested.

For a new management/edge installation, bootstrap checks the native archive and
profile archive, verifies the catalog and each component against the trusted
manifest, and creates the product's hash-named read-only bundle cache. Explicit
foundation remains foundation only. No missing/local-only full catalog falls
back to foundation. Customer configuration, kubeconfig, state and approval stay
explicit.

For existing installations, `--program adoption -- plan` downloads only the
separate `pillars-adoption` archive. It does not select a management profile or
need service-backend, installer catalog, Docker host or a platform account. The
customer supplies its own cluster identity, exact adoption policy/configuration,
private state and prepared signed artifact storage. After reviewing the plan,
call the downloaded program's `reconcile` with `--approve` and the exact
`--expect-digest`; bootstrap also accepts that explicit command into a new
destination. `plan` rejects approval flags, and missing adoption assets never
select another native program.

`prepare-adoption-artifact.py` is the independent build/CI preparation helper,
published unchanged from its reviewed source with checksums and provenance. It
requires an explicitly selected official cosign executable and its trusted hash.
Neither Python nor cosign is required by the native adoption runtime, which
validates the prepared files and reviewed commitments itself.

Images must be anonymously pullable before announcing public installation.
Build, registry and source checks do not establish fresh installation, data-safe
legacy adoption, browser or consumer acceptance. Those require separate actual
native receipts and scoped functional probes. SSH provisioning, public business
traffic and cross-cluster traffic retain their own acceptance boundaries. No
release tag or production apply is created by these packaging source changes.
