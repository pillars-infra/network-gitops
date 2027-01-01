# How the installer uses the products

PublicEdge, AdvancedFabric and AmongClusters each build, test, sign and publish their own files. This repository
only says which release of each it uses. It holds no copy of a product file, does not compile or render any, and its
own releases contain none.

| File | What it says |
| --- | --- |
| `products.json` | The only list of versions: one release, commit and manifest digest for each product |
| `catalog.json` | Which components a profile installs, which product owns each, and the questions asked |
| `products.py` | Downloads the listed releases without credentials, checks them, and writes the installer's catalog |

A product release is used only if all of this holds:

- its `delivery-manifest.json` has the listed digest, release and commit, and GitHub confirms the product's own
  workflow built it (`products.py attest`);
- every component file has the digest in that manifest;
- every image has a digest, and every Pillars image is listed in that manifest;
- every setting a component asks for is one the profile offers.

The customer's installer downloads each component file from the product's release and checks its digest again.

## New product releases

`product-versions.yml` looks once a day, or when started by hand. It changes `products.json`, runs the tests, which install on an empty
cluster, and opens a pull request. Where the organization does not let workflows open one, it opens an Issue that
names the tested branch. To do the same by hand, run `products.py update`.

## Changes to what the two sides agree on

The agreement is the component file (`<componentId>.bundle.json`, `schemaVersion` 1), its name, and the settings it may
ask for. Products and the installer are released at different times, so a change takes three steps:

1. The installer accepts both the old and the new form, and is released.
2. The product publishes the new form.
3. The installer drops the old form once `products.json` no longer names a release that uses it.

A setting is added to the profile in `catalog.json` before a component asks for it. A component keeps its
`componentId` and resource names, because an installed cluster is upgraded in place by those names.

Published releases are never changed or removed. An older installer keeps working with the releases it names.
