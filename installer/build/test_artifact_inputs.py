import importlib.util,io,pathlib,tarfile,tempfile,unittest
spec=importlib.util.spec_from_file_location('fetch_inputs',pathlib.Path(__file__).with_name('fetch_component_charts.py'));m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
def archive(name,body=b'x',link=False):
 b=io.BytesIO()
 with tarfile.open(fileobj=b,mode='w:gz')as t:
  c=tarfile.TarInfo('chart/Chart.yaml');c.size=6;t.addfile(c,io.BytesIO(b'name:x'))
  x=tarfile.TarInfo(name)
  if link:x.type=tarfile.SYMTYPE;x.linkname='/etc/passwd';t.addfile(x)
  else:x.size=len(body);t.addfile(x,io.BytesIO(body))
 return b.getvalue()
class Inputs(unittest.TestCase):
 def test_owner_image_chain_rejects_missing_and_tampered_pins(self):
  trusted={k:'ghcr.io/owner@sha256:'+'a'*64 for names in m.IMAGE_KEYS.values()for k in names.values()};m.validate_image_pins(trusted,dict(trusted))
  tampered=dict(trusted);tampered['among-runtime']='ghcr.io/owner@sha256:'+'b'*64
  with self.assertRaises(AssertionError):m.validate_image_pins(trusted,tampered)
  incomplete=dict(trusted);incomplete.pop('fabric-api')
  with self.assertRaises(AssertionError):m.validate_image_pins(incomplete,incomplete)
 def test_escape_and_links_rejected(self):
  for name,link in [('chart/../escaped',False),('chart/linked',True)]:
   with tempfile.TemporaryDirectory()as d:
    with self.assertRaises(AssertionError):m.extract(archive(name,link=link),pathlib.Path(d)/'out')
 def test_same_embedded_chart_is_verified_but_conflict_refused(self):
  with tempfile.TemporaryDirectory()as d:
   p=pathlib.Path(d)/'out';blob=archive('chart/values.yaml',b'ok');m.extract(blob,p);m.extract(blob,p)
   with self.assertRaises(AssertionError):m.extract(archive('chart/values.yaml',b'changed'),p)
if __name__=='__main__':unittest.main()
