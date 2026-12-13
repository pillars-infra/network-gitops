from copy import deepcopy
import json
from pathlib import Path
import unittest

import yaml
from atlantic_session_repair import prepare_session, session_field, NAME, NS


class AtlanticTransition(unittest.TestCase):
    def test_two_phases_and_drift(self):
        raw = (Path(__file__).resolve().parents[2] /
               "releases/networking-native-atlantic-among-clusters/resources.yaml").read_bytes()
        resources = []
        for d in yaml.safe_load_all(raw):
            if not d or d["metadata"]["name"] != NAME or d["kind"] not in ("Deployment", "NetworkPolicy"):
                continue
            plural = {"Deployment": "deployments", "NetworkPolicy": "networkpolicies"}[d["kind"]]
            resources.append(dict(path=f"/apis/{d['apiVersion']}/namespaces/{NS}/{plural}/{NAME}",
                                  document=d, ownership="infra-managed", expectedUID="bound",
                                  retain=False, upgradePointers=[]))
        recipe = dict(targetUID="customer", kind="CustomerNetworkRecipe", schemaVersion=1,
                      fieldManager="pillars-installer", resources=resources)
        original = deepcopy(recipe)
        def field(r):
            return session_field(next(x["document"] for x in r["resources"]
                                      if x["document"]["kind"] == "Deployment"))[0]
        session, = json.loads(field(recipe)["value"])
        session["endpoints"][:2] = ["one.invalid:443", "two.invalid:443"]
        field(recipe)["value"] = json.dumps([session])
        phase, first = prepare_session(recipe, "customer", raw)
        self.assertEqual(phase, "policy-only")
        self.assertTrue(field(first) == field(recipe))
        phase, last = prepare_session(first, "customer", raw)
        self.assertEqual(phase, "session-only")
        self.assertTrue(field(last) == field(original))
        field(last)["value"] = field(first)["value"]
        self.assertTrue(last == first)
        for invalid, target, source in [(original, "customer", raw), (recipe, "wrong", raw),
                                        (recipe, "customer", raw + b" ")]:
            with self.assertRaises(ValueError):
                prepare_session(invalid, target, source)
        next(r for r in resources if r["document"]["kind"] == "NetworkPolicy")["document"]["spec"] = {}
        with self.assertRaisesRegex(ValueError, "egress policy drift"):
            prepare_session(recipe, "customer", raw)
