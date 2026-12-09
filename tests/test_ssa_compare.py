import sys
from pathlib import Path
import unittest
root = next(p for p in Path(__file__).resolve().parents if (p/'operations/releases/ssa_compare.py').exists())
sys.path.insert(0, str(root/'operations/releases'))
from ssa_compare import retry_read_conflict, safe_failure_reason

class CompareRetryTest(unittest.TestCase):
    def test_reloads_live_read_on_version_race(self):
        reads = []
        def project():
            reads.append(len(reads))
            if len(reads) < 2: raise RuntimeError('the object has been modified; latest version')
            return False
        self.assertFalse(retry_read_conflict(project))
        self.assertEqual(len(reads), 2)

    def test_repeated_races_stop_after_three_reads(self):
        reads = []
        def project():
            reads.append(1)
            raise RuntimeError('the object has been modified')
        with self.assertRaises(RuntimeError): retry_read_conflict(project)
        self.assertEqual(len(reads), 3)

    def test_field_conflicts_and_auth_are_never_retried(self):
        for message in ('conflict with field manager', 'Forbidden', 'timed out'):
            reads = []
            def project():
                reads.append(1)
                raise RuntimeError(message)
            with self.assertRaises(RuntimeError): retry_read_conflict(project)
            self.assertEqual(len(reads), 1)

    def test_safe_reason_never_exposes_error_payload(self):
        self.assertEqual(safe_failure_reason(RuntimeError('conflict with manager: private-value')), 'SSA field ownership conflict')

    def test_kubernetes_plural_conflicts_and_redacted_categories_are_classified(self):
        for message, expected in (
            ('Apply failed with 2 conflicts: conflicts with manager: private-value', 'SSA field ownership conflict'),
            ('restricted command failed; category=field-ownership-conflict; diagnostics withheld', 'SSA field ownership conflict'),
            ('restricted command failed; category=resource-version-conflict; diagnostics withheld', 'concurrent object update after bounded read-only retries'),
            ('restricted command failed; category=forbidden; diagnostics withheld', 'authorization denied'),
            ('restricted command failed; category=transient; diagnostics withheld', 'API transport or availability failure'),
            ('Unable to connect to the server: EOF private-value', 'API transport or availability failure'),
            ('connection reset by peer private-value', 'API transport or availability failure'),
        ):
            self.assertEqual(safe_failure_reason(RuntimeError(message)), expected)
            self.assertNotIn('private-value', safe_failure_reason(RuntimeError(message)))

    def test_transient_dns_projection_reloads_live_before_retry(self):
        reads = []
        def project():
            reads.append(1)
            if len(reads) < 2:
                raise RuntimeError('Unable to connect to the server: dial tcp: lookup API: server misbehaving')
            return False
        delays = []
        self.assertFalse(retry_read_conflict(project, sleeper=delays.append))
        self.assertEqual(len(reads), 2)
        self.assertEqual(delays, [1])

    def test_persistent_dns_failure_is_bounded_and_not_accepted(self):
        reads = []
        def project():
            reads.append(1)
            raise RuntimeError('lookup API: server misbehaving')
        delays = []
        with self.assertRaises(RuntimeError):
            retry_read_conflict(project, sleeper=delays.append)
        self.assertEqual(len(reads), 3)
        self.assertEqual(delays, [1, 2])
        self.assertEqual(safe_failure_reason(RuntimeError('lookup private: server misbehaving')),
                         'API transport or availability failure')

    def test_missing_dns_record_is_not_treated_as_transient(self):
        reads = []
        def project():
            reads.append(1)
            raise RuntimeError('lookup API: no such host')
        with self.assertRaises(RuntimeError):
            retry_read_conflict(project)
        self.assertEqual(len(reads), 1)
