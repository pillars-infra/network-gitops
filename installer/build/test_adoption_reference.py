import unittest
from prepare_adoption_artifact import validate_reference

class ReferenceContract(unittest.TestCase):
    def test_customer_owned_harbor_and_port(self):
        ref='oci://harbor.customer.example:5443/customer/network@sha256:'+'a'*64
        self.assertEqual(validate_reference(ref),ref)
    def test_unsafe_or_floating_references_fail(self):
        digest='a'*64
        for ref in [f'oci://user:password@harbor.example/team/net@sha256:{digest}',f'oci://harbor.example/a/../net@sha256:{digest}',f'oci://harbor.example/a/%2e%2e/net@sha256:{digest}',f'oci://harbor.example/team/net@sha256:{digest}?token=x',f'oci://harbor.example/team/net@sha256:{digest}#fragment',f'oci://harbor.example/team/net@sha256:{digest}\n','oci://harbor.example/team/net:latest',f'oci://--output=evil/team/net@sha256:{digest}']:
            with self.subTest(ref=ref),self.assertRaises((ValueError,TypeError)):
                validate_reference(ref)
if __name__=='__main__':unittest.main()
