This directory is the release gate for the complete product catalog. A candidate
publish must contain `lock.json` and its exact flat `*.bundle.json` files.

The lock must declare `localOnly: false`, include management and edge profiles,
and use the literal `${PILLARS_TASK_IMAGE}` for `taskImage`. The release job binds
that field to the multiarch task digest built from the same tagged source.
Each bundleUrl must name its flat asset on this exact installer-v release,
with matching files present here for independent asset publication. Local bundleFile
references are forbidden in public locks. Every component bundle digest is verified, and local or mutable image references
are rejected. No foundation-only fallback is published as a complete product.

The lock and bundles are populated only after anonymous component-image pulls and
full-profile acceptance. Missing inputs intentionally block candidate publication.
Python is used only by the release builder, never by the customer runtime.

## Product release pins

Keep each supplier's original delivery-manifest.json bytes under
`manifests/<repository>-<release>.json`. When updating a product or CLI pin,
download the manifest from its owner release and run
`python3 installer/release/supplier_pins.py` from the repo root with an
authenticated GitHub CLI. This review step verifies GitHub provenance for
each distinct manifest against the supplier workflow and source commit.

The offline installer build compares these reviewed manifests with
`source-lock.json`, `../cli-lock.json` and every product bundle. CLI tags may
advance separately. The AdvFab runtime uses external dataplane images, so its
chart source revision and bundle digest are locked independently of the
supplier API image. The installer does not rebuild supplier images or CLIs.

The relay for outside computers has its own release line, `node-v*`. To move to a new
one, run `python3 installer/build/add_edge_node.py node-vX.Y.Z` with Helm installed,
then open a pull request. Its checks verify the provenance of every supplier release.
