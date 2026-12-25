from copy import deepcopy
import unittest

from prepare_node_relief import UNREACHABLE, prepare

REQUIRED = "requiredDuringSchedulingIgnoredDuringExecution"


def resource(kind, name, pod):
    path = f"/apis/apps/v1/namespaces/net/{kind.lower()}s/{name}"
    return dict(id=path[1:], path=path, ownership="infra-managed", retain=False, expectedUID="uid",
                upgradePointers=["/spec/template/spec/containers/0/image"],
                document=dict(apiVersion="apps/v1", kind=kind, metadata=dict(name=name, namespace="net"),
                              spec=dict(template=dict(spec=dict(pod, containers=[dict(image="i")])))))


def recipe():
    tolerations = [dict(key="window", operator="Equal", value="closed", effect="NoSchedule"),
                   dict(key="agent", operator="Exists", effect="NoSchedule")]
    affinity = {"nodeAffinity": {REQUIRED: {"nodeSelectorTerms": [{"matchExpressions": [
        dict(key="kubernetes.io/hostname", operator="In", values=["one", "two", "small"])]}]}}}
    return dict(targetUID="t", kind="CustomerNetworkRecipe", schemaVersion=1, fieldManager="pillars-installer",
                resources=[resource("Deployment", "pinned", dict(nodeName="far", tolerations=tolerations)),
                           resource("DaemonSet", "events", dict(affinity=affinity)),
                           resource("Deployment", "other", {})])


ARGS = dict(deployment="net/pinned", daemonset="net/events", node="small")


class NodeRelief(unittest.TestCase):
    def test_two_steps(self):
        base = recipe()
        phase, amended, _, ids = prepare(base, "t", **ARGS)
        self.assertEqual((phase, ids), ("policy-only", None))
        self.assertEqual([r["document"] for r in amended["resources"]], [r["document"] for r in base["resources"]])
        self.assertEqual(base, recipe())
        phase, final, changes, ids = prepare(amended, "t", **ARGS)
        self.assertEqual(phase, "values-only")
        self.assertEqual(ids, [r["id"] for r in base["resources"][:2]])
        self.assertEqual([r["upgradePointers"] for r in final["resources"]],
                         [r["upgradePointers"] for r in amended["resources"]])
        pinned, events, other = [r["document"]["spec"]["template"]["spec"] for r in final["resources"]]
        self.assertEqual(pinned["tolerations"][0], recipe()["resources"][0]["document"]["spec"]["template"]["spec"]["tolerations"][0])
        self.assertEqual(pinned["tolerations"][1], dict(key=UNREACHABLE, operator="Exists", effect="NoExecute"))
        values = events["affinity"]["nodeAffinity"][REQUIRED]["nodeSelectorTerms"][0]["matchExpressions"][0]["values"]
        self.assertEqual(values, ["one", "two", "one"])
        self.assertEqual(other, base["resources"][2]["document"]["spec"]["template"]["spec"])
        self.assertEqual(len(changes), 3)
        with self.assertRaises(ValueError):
            prepare(final, "t", **ARGS)

    def test_refuses_unexpected_input(self):
        def pod(r, i):
            return r["resources"][i]["document"]["spec"]["template"]["spec"]
        def unpinned(r): del pod(r, 0)["nodeName"]
        def no_slot(r): pod(r, 0)["tolerations"].pop()
        def last_node(r): pod(r, 1)["affinity"]["nodeAffinity"][REQUIRED]["nodeSelectorTerms"][0]["matchExpressions"][0]["values"][:] = ["small"]
        def retained(r): r["resources"][1]["retain"] = True
        def other_target(r): r["targetUID"] = "x"
        for mutate in (unpinned, no_slot, last_node, retained, other_target):
            changed = deepcopy(recipe())
            mutate(changed)
            with self.subTest(mutate.__name__), self.assertRaises(ValueError):
                prepare(changed, "t", **ARGS)


if __name__ == "__main__":
    unittest.main()
