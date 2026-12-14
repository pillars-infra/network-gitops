import json
from unittest.mock import patch
import tempfile
from customer_file_catalog import update
import unittest
from pathlib import Path
import prepare_publicedge_upgrade as pe
from stage_customer_upgrade import encode, digest, stage, publish, mount_revision, promote


class CustomerTransition(unittest.TestCase):
    def test_api_verifier_stages(self):
        import prepare_publicedge_api as api
        manifest = encode({"images":{"api":api.REPO + "f"*64}})
        prepare = api.installation_transition("auth.example.org")
        resource = dict(ownership="infra-managed", expectedUID="live", retain=False, upgradePointers=[],
            path="/apis/apps/v1/namespaces/network/deployments/" + api.NAME,
            document=dict(kind="Deployment", apiVersion="apps/v1", metadata=dict(name=api.NAME,namespace="network"),
            spec=dict(template=dict(spec=dict(containers=[dict(name="api",image=api.BASE)])))))
        recipe = dict(targetUID="one",kind="CustomerNetworkRecipe",schemaVersion=1,
                      fieldManager="pillars-installer",resources=[resource])
        with patch.object(api,"MANIFEST",digest(manifest)[7:]):
            for expected in ("policy-only","api-image","installation-verifier"):
                phase,recipe=prepare(recipe,"one",manifest)
                self.assertEqual(phase,expected)
            with self.assertRaises(ValueError):
                prepare(recipe,"one",manifest)
            with self.assertRaises(ValueError):
                prepare(recipe,"two",manifest)
        self.assertEqual(resource["upgradePointers"],[])
        with self.assertRaises(ValueError):
            api.installation_transition("auth.example.org/redirect")

    def test_separate_commits(self):
        image = "ghcr.io/example/edge@sha256:" + "a" * 64
        manifest = encode(dict(artifacts=[dict(id="controller-image", reference=image)]))
        recipe = dict(schemaVersion=1, kind="CustomerNetworkRecipe", targetUID="one",
                      fieldManager="pillars-installer", resources=[])
        for name, (kind, container) in pe.WORKLOADS.items():
            pod = dict(containers=[dict(name=container, image=pe.BASE)])
            doc = dict(apiVersion="apps/v1", kind=kind, metadata=dict(name=name, namespace="regional-routing"),
                       spec=dict(template=dict(spec=pod)))
            path = f"/apis/apps/v1/namespaces/regional-routing/{kind.lower()}s/{name}"
            recipe["resources"].append(dict(path=path, document=doc, ownership="infra-managed",
                                            retain=False, upgradePointers=[]))
        sha = digest(encode(recipe))
        catalog = encode(dict(schemaVersion=1, profile="customer", recipeSha256=sha))
        record = dict(name="pillars-network-installation", namespace="kube-system", uid="record")
        config = dict(profile="customer", customer=dict(targetUID="one", recipeSha256=sha,
                      catalogSha256=digest(catalog), record=record, recipeFile="/mounted/recipe.json",
                      baselineRecipeFile="/mounted/baseline-recipe.json", catalogFile="/mounted/catalog.json"))
        def current(**changes):
            live = dict(schemaVersion=1, mode="customer", state="ready", fieldManager="pillars-installer",
                        targetUID="one", runtimeReceipt={"outcome": "applied"}, recipeSha256=sha,
                        catalogSha256=digest(catalog)) | changes
            meta = record | {"annotations": {"infra.pillars.io/installation": "one",
                                            "infra.pillars.io/managed-by": "pillars-installer"}}
            return dict(kind="ConfigMap", metadata=meta, data={"installation.json": json.dumps(live)})
        receipt = current()
        for change in [dict(state="pending"), dict(targetUID="other"), dict(runtimeReceipt={"outcome": "failed"}),
                       dict(recipeSha256="old"), dict(catalogSha256="bad")]:
            with self.assertRaises(ValueError):
                stage(config, recipe, catalog, current(**change), manifest)
        with patch.object(pe, "MANIFEST", digest(manifest)[7:]):
            phase, first = stage(config, recipe, catalog, receipt, manifest)
            self.assertEqual(phase, "policy-only")
            self.assertEqual(first["baseline-recipe.json"], encode(recipe))
            self.assertEqual(first["recipe.json"].count(pe.BASE.encode()), 6)
            rev = digest(first["recipe.json"])[7:]
            mounted = mount_revision(first, "lab")
            self.assertEqual(json.loads(mounted["config.json"])["customer"]["recipeFile"],
                             f"/mounted/revisions/lab/{rev}/recipe.json")
            with self.assertRaises(ValueError):
                mount_revision(first, "../other")
            with self.assertRaises(ValueError):
                promote(config, recipe, catalog, receipt, manifest, rev)
            inputs = (json.loads(first["config.json"]), json.loads(first["recipe.json"]), first["catalog.json"])
            with self.assertRaises(ValueError):
                stage(*inputs, receipt, manifest)
            receipt = current(recipeSha256=digest(first["recipe.json"]), catalogSha256=digest(first["catalog.json"]))
            self.assertEqual(promote(config, recipe, catalog, receipt, manifest, rev)[1], first)
            with self.assertRaises(ValueError):
                promote(config, recipe, catalog, receipt, manifest, "f" * 64)
            with tempfile.TemporaryDirectory() as tmp:
                store = Path(tmp)
                active = store / "current"
                initial = publish(store, {"lab.json": encode(config), "recipe.json": encode(recipe),
                                          "catalog.json": catalog, "baseline-recipe.json": encode(recipe)})
                active.symlink_to(initial)
                args = store, "lab", sha
                for _ in range(2):
                    self.assertEqual(update(*args, current(), manifest)["recipeRevision"], rev)
                staged = active / "revisions" / "lab" / rev / "catalog.json"
                with self.assertRaises(ValueError):
                    update(*args, current(), manifest, rev)
                staged.write_bytes(b"{}")
                with self.assertRaises(ValueError):
                    update(*args, receipt, manifest, rev)
                self.assertEqual(active.resolve(), (store / initial).resolve())
                staged.write_bytes(first["catalog.json"])
                self.assertTrue(update(*args, receipt, manifest, rev)["promoted"])
                self.assertEqual((active / "lab.json").read_bytes(), first["config.json"])
                with self.assertRaisesRegex(ValueError, "stale baseline"):
                    update(*args, receipt, manifest, rev)
                next_args = store, "lab", "sha256:" + rev
                image_stage = update(*next_args, receipt, manifest)
                self.assertEqual(image_stage["phase"], "image-only")
                image_rev = image_stage["recipeRevision"]
                image_dir = active / "revisions" / "lab" / image_rev
                applied = current(recipeSha256="sha256:" + image_rev,
                                  catalogSha256=digest((image_dir / "catalog.json").read_bytes()))
                update(*next_args, applied, manifest, image_rev)
                self.assertEqual((active / "recipe.json").read_bytes().count(image.encode()), 6)
                self.assertEqual((store / initial / "recipe.json").read_bytes(), encode(recipe))
            phase, second = stage(*inputs, receipt, manifest)
            self.assertEqual(phase, "image-only")
            self.assertEqual(second["baseline-recipe.json"], first["recipe.json"])
            self.assertEqual(second["recipe.json"].count(image.encode()), 6)
            self.assertEqual(json.loads(second["config.json"])["customer"]["recipeFile"], "/mounted/recipe.json")
            committed = current(recipeSha256=digest(second["recipe.json"]), catalogSha256=digest(second["catalog.json"]))
            self.assertEqual(promote(*inputs, committed, manifest, digest(second["recipe.json"])[7:])[1], second)
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / publish(tmp, second)
                for name, data in second.items():
                    self.assertEqual((root / name).read_bytes(), data)
                    self.assertEqual((root / name).stat().st_mode & 0o777, 0o600)
