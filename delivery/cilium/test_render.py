import hashlib,json,pathlib,subprocess,tempfile,unittest,sys
ROOT=pathlib.Path(__file__).resolve().parent
class CiliumBundle(unittest.TestCase):
 def test_digest_and_semantic_bindings(self):
  self.assertEqual(hashlib.sha256((ROOT/'cilium-1.21.0-dev.tgz').read_bytes()).hexdigest(),'5eea9d46a5afb92d5ce8b6456b8288b39159fbfd4c4b71efc8a44116105a6147')
  with tempfile.TemporaryDirectory()as d:
   subprocess.run([sys.executable,str(ROOT/'render.py'),'--output',d],check=True,stdout=subprocess.DEVNULL)
   b=json.loads((pathlib.Path(d)/'cilium.bundle.json').read_text());r={x['resourceId']:x['document']for x in b['resources']}
   self.assertEqual(b['componentId'],'cilium');self.assertGreater(len(r),10)
   hosts=[x for x in b['bindings']if x['input']=='network.apiServerHost'];self.assertTrue(hosts)
   for x in hosts:
    self.assertTrue(x['jsonPointer'].endswith('/value'));self.assertNotIn('Probe',x['jsonPointer'])
   self.assertTrue(any(x['input']=='network.podCIDR'for x in b['bindings']))
   self.assertTrue(any(x['input']=='network.apiServerPort'for x in b['bindings']))
   for row in b['resources']:self.assertEqual(row['ownership'],'infra-managed')
if __name__=='__main__':unittest.main()
