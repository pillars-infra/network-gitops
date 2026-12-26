import unittest
from handoff import verify


def fixture():
    data = dict(productManager="product", previousManager="installer")
    for i, (stage, owners) in enumerate([("before", ["installer"]), ("shared", ["installer", "product"]),
                                        ("released", ["product"]), ("upgraded", ["product"]), ("rollback", ["product"])]):
        managed = [dict(manager=m, apiVersion="v1", fieldsV1={"f:data": {"f:runtime.json": {}}}) for m in owners]
        data[stage] = dict(clusterUID="customer", object=dict(apiVersion="v1", kind="ConfigMap",
            metadata=dict(name="runtime", uid="u", namespace="test", resourceVersion=str(i), managedFields=managed),
            data={"runtime.json": '{"routes":{"active":true}}'}))
    return data


class TestHandoff(unittest.TestCase):
    def test_transfer(self):
        self.assertEqual(verify(fixture())["checkedFields"], 1)

    def test_drift(self):
        for stage in ("shared", "released", "upgraded", "rollback"):
            for change in ("cluster", "owner", "value"):
                data = fixture()
                snap = data[stage]
                if change == "cluster":
                    snap["clusterUID"] = "other"
                elif change == "owner":
                    snap["object"]["metadata"]["managedFields"] = []
                else:
                    snap["object"]["data"]["runtime.json"] = '{"routes":{"active":1}}'
                with self.assertRaises(ValueError):
                    verify(data)
