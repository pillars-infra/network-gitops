import unittest

from operations.customers.consumer_path import reduce_path


EXPECTED = dict(subject="demo/reader", targetUid="edge-a", targetRevision="7",
                domain="example.test", route="/catalog", session="session-a",
                method="Catalog.Get", requestId="request-a")


def fake(rbac="allowed", rpc="ok"):
    return [dict(path=EXPECTED.copy(), stage=stage, receipt=receipt, result=result)
            for stage, receipt, result in (("rbac", "auth-1", rbac), ("consumer_rpc", "read-1", rpc))
            if result is not None]


class ConsumerPath(unittest.TestCase):
    def test_outcomes(self):
        for auth, rpc, outcome in [
            ("allowed", "ok", "success"),
            ("allowed", None, "unknown"),
            (None, "ok", "unknown"),
            (None, None, "unknown"),
            ("unknown", "ok", "unknown"),
            ("allowed", "unknown", "unknown"),
            ("denied", None, "denied"),
            ("denied", "transport_failed", "denied"),
            ("allowed", "denied", "denied"),
            ("allowed", "transport_failed", "transport_failed"),
            (None, "transport_failed", "transport_failed"),
        ]:
            with self.subTest(auth=auth, rpc=rpc):
                self.assertEqual(reduce_path(EXPECTED, reversed(fake(auth, rpc)), set()),
                                 dict(verdict=outcome, rbac=auth or "unknown", consumer_rpc=rpc or "unknown"))

    def test_exact_binding(self):
        for index in (0, 1):
            for key in EXPECTED:
                with self.subTest(index=index, key=key):
                    batch = fake()
                    batch[index]["path"][key] += "-other"
                    with self.assertRaisesRegex(ValueError, "mismatch"):
                        reduce_path(EXPECTED, batch, set())

    def test_replay(self):
        seen = set()
        reduce_path(EXPECTED, fake(), seen)
        for index in (0, 1):
            batch = fake()
            batch[index]["receipt"] = "fresh"
            with self.assertRaisesRegex(ValueError, "reused"):
                reduce_path(EXPECTED, batch, seen)
            self.assertEqual(seen, {"auth-1", "read-1"})

    def test_invalid_batches_are_atomic(self):
        batches = [fake("denied"), fake(rpc=True), fake(rpc="http_200")]
        for change in [dict(receipt="auth-1"), dict(receipt=" "), dict(stage="rbac", result="allowed"),
                       dict(stage="admin_rpc"), dict(extra=True)]:
            batch = fake()
            batch[1].update(change)
            batches.append(batch)
        for batch in batches:
            seen = set()
            with self.assertRaises(ValueError):
                reduce_path(EXPECTED, batch, seen)
            self.assertFalse(seen)

    def test_invalid_expectation(self):
        for path in ({}, dict(EXPECTED, subject=""), dict(EXPECTED, session=None), dict(EXPECTED, session="x"*257),
                     dict(EXPECTED, session="opaque session")):
            with self.assertRaises(ValueError):
                reduce_path(path, [], set())
