#!/usr/bin/env python3
"""The rules between this installer and the products it references. No network."""
import hashlib
import json
import unittest

import prepare_clis
import products as p

IMAGE = "ghcr.io/pillars-infra/%s@sha256:" + "1" * 64
TASK = "ghcr.io/pillars-infra/pillars-task@sha256:" + "2" * 64


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class World:
    """Invented releases of the three products, with every file the real catalog asks for."""

    def __init__(self):
        self.catalog = json.loads((p.HERE / "catalog.json").read_text())
        self.files, self.products = {}, {"schemaVersion": 1, "products": {}}
        self.contents = {line: {} for line in p.LINES}
        for component in self.catalog["components"]:
            if "builtin" in component:
                continue
            name, line = component["componentId"], component.get("product")
            bundle = {"schemaVersion": 1, "componentId": name, "healthChecks": [], "bindings": [{"input": "installation.namespace"}],
                      "resources": [{"document": {"image": IMAGE % line.split("/")[0] if line else "quay.io/x/y@sha256:" + "3" * 64}}]}
            if line:
                self.contents[line][f"{name}.bundle.json"] = bundle
            else:
                raw = json.dumps(bundle).encode()
                component["bundleSha256"], self.files[component["bundleUrl"]] = "sha256:" + sha(raw), raw
        for line, about in p.LINES.items():
            self.release(line, about["tags"] + "1.0.0")

    def release(self, line, tag):
        about, files = p.LINES[line], {}
        for name, value in self.contents[line].items():
            raw = json.dumps(value).encode()
            files[name] = "sha256:" + sha(raw)
            self.files[f"{p.repository(line)}/releases/download/{tag}/{name}"] = raw
        for name in ["LICENSE", "fabric-api-" + tag.removeprefix("api-v") + ".tgz"] + [f"{about.get('cli')}-linux-{a}" for a in ("amd64", "arm64")]:
            files[name] = "sha256:" + "4" * 64
        raw = json.dumps({"schemaVersion": 1, "release": tag, "sourceCommit": "5" * 40,
                          "images": {"api": IMAGE % line.split("/")[0]}, "files": files}).encode()
        pin = {"release": tag, "sourceCommit": "5" * 40, "manifestSHA256": sha(raw)}
        self.files[p.asset(line, pin, "delivery-manifest.json")] = raw
        self.products["products"][line] = pin

    def lock(self):
        released = p.manifests(self.products, self.files.__getitem__)
        return p.lock(self.products, self.catalog, released, "installer-v1", TASK, self.files.__getitem__)


class Products(unittest.TestCase):
    def setUp(self):
        self.world = World()

    def refused(self, reason):
        with self.assertRaisesRegex((ValueError, KeyError), reason):
            self.world.lock()

    def test_every_product_file_is_referenced_at_its_own_release(self):
        lock = self.world.lock()
        owners = {c["componentId"]: c["product"] for c in self.world.catalog["components"] if "product" in c}
        self.assertEqual(set(owners.values()), set(p.LINES))
        for entry in lock["components"]:
            self.assertNotIn("product", entry)
            if entry["componentId"] in owners:
                self.assertTrue(entry["bundleUrl"].startswith(p.repository(owners[entry["componentId"]]) + "/releases/download/"))
        self.assertFalse(lock["localOnly"])

    def test_this_repository_keeps_no_copy_of_a_product_file(self):
        self.assertEqual([], [str(f) for f in p.HERE.rglob("*.bundle.json")])

    def test_the_real_list_names_one_fixed_release_for_each_product(self):
        listed = json.loads((p.HERE / "products.json").read_text())["products"]
        self.assertEqual(set(listed), set(p.LINES))
        for line, pin in listed.items():
            self.assertTrue(pin["release"].startswith(p.LINES[line]["tags"]))

    def test_changed_files_are_refused(self):
        for name in ("delivery-manifest.json", "among-hub.bundle.json"):
            with self.subTest(name):
                self.world = World()
                url = next(u for u in self.world.files if u.endswith(name) and "among-clusters" in u)
                self.world.files[url] += b" "
                self.refused("differs")

    def test_another_commit_or_a_floating_release_is_refused(self):
        pin = self.world.products["products"]["among-clusters"]
        for change, reason in (({"sourceCommit": "6" * 40}, "another release"), ({"release": "latest"}, "fixed release")):
            with self.subTest(change):
                before = dict(pin)
                pin.update(change)
                self.refused(reason)
                pin.update(before)

    def test_a_product_change_this_installer_cannot_serve_is_refused(self):
        line, name = "among-clusters", "among-hub.bundle.json"
        for change, reason in ((lambda b: b["bindings"].append({"input": "among.newQuestion"}), "does not offer"),
                               (lambda b: b.update(schemaVersion=2), "another component"),
                               (lambda b: b["resources"][0]["document"].update(image="example.test/a:latest"), "no digest"),
                               (lambda b: b["resources"][0]["document"].update(image=IMAGE % "other"), "does not list")):
            with self.subTest(reason):
                self.world = World()
                change(self.world.contents[line][name])
                self.world.release(line, "api-v1.0.1")
                self.refused(reason)
        self.world = World()
        del self.world.contents[line][name]
        self.world.release(line, "api-v1.0.1")
        self.refused("does not publish")

    def test_the_three_programs_come_from_their_own_releases(self):
        world = self.world
        lock = p.clis(world.products, p.manifests(world.products, world.files.__getitem__))
        script = prepare_clis.render(lock)
        for line, about in p.LINES.items():
            if "cli" in about:
                self.assertIn(f"{p.repository(line)}/releases/download/api-v1.0.0/{about['cli']}-linux-", script)

    def test_the_newest_finished_release_of_its_own_line_is_chosen(self):
        def release(tag, day, draft=False, done=True):
            return {"tag_name": tag, "published_at": f"2026-01-0{day}T00:00:00Z", "draft": draft,
                    "assets": [{"name": "delivery-manifest.json"}] if done else []}
        listed = [release("api-v1", 1), release("api-v2", 2), release("node-v9", 5), release("v3", 6),
                  release("api-v3", 7, draft=True), release("api-v4", 8, done=False)]
        self.assertEqual(p.newest("among-clusters", listed), "api-v2")
        self.assertEqual(p.newest("among-clusters/edge-node", listed), "node-v9")


if __name__ == "__main__":
    unittest.main()
