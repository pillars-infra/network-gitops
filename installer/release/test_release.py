#!/usr/bin/env python3
"""Release trust-boundary regression; no cluster or network writes."""
import hashlib,io,json,os,pathlib,subprocess,tarfile,tempfile,unittest,sys
HERE=pathlib.Path(__file__).resolve().parent
class Release(unittest.TestCase):
 def test_catalog_gate(self):
  with tempfile.TemporaryDirectory() as t:
   root=pathlib.Path(t);src=root/'src';src.mkdir();bundle=b'{"schemaVersion":1,"resources":[{"document":{"image":"ghcr.io/pillars-infra/example@sha256:'+b'a'*64+b'"}}]}'
   (src/'x.bundle.json').write_bytes(bundle)
   lock={'schemaVersion':1,'localOnly':False,'taskImage':'${PILLARS_TASK_IMAGE}','profiles':[{'profileId':'management'},{'profileId':'edge'}],'components':[{'bundleUrl':'https://github.com/pillars-infra/network-gitops/releases/download/installer-vtest/x.bundle.json','bundleSha256':'sha256:'+hashlib.sha256(bundle).hexdigest()}]}
   def call(name):return subprocess.run(['python3',str(HERE/'prepare_catalog.py'),'--release','installer-vtest','--source',str(src),'--output',str(root/name),'--task-image','ghcr.io/pillars-infra/pillars-task@sha256:'+'b'*64],capture_output=True)
   (src/'lock.json').write_text(json.dumps(lock));self.assertEqual(call('good').returncode,0)
   original_url=lock['components'][0]['bundleUrl'];lock['components'][0]['bundleUrl']='https://example.invalid/x.bundle.json';(src/'lock.json').write_text(json.dumps(lock));self.assertNotEqual(call('wrong-url').returncode,0)
   lock['components'][0]['bundleUrl']=original_url;(src/'lock.json').write_text(json.dumps(lock));(src/'x.bundle.json').write_bytes(b'tampered');self.assertNotEqual(call('wrong-bytes').returncode,0);(src/'x.bundle.json').write_bytes(bundle)
   lock['localOnly']=True;(src/'lock.json').write_text(json.dumps(lock));self.assertNotEqual(call('bad').returncode,0);self.assertFalse((root/'bad').exists())
 def test_bootstrap_verified_download_and_tamper_rejection(self):
  with tempfile.TemporaryDirectory() as t:
   r=pathlib.Path(t);assets=r/'assets';assets.mkdir();tools=r/'tools';tools.mkdir()
   binary=b'#!/bin/sh\nprintf "%s\\n" "$@" > "$PILLARS_TEST_RECEIPT"\n'
   lock=b'{"localOnly":false}'
   for name,members in [('pillars-installer-linux-amd64.tar.gz',{'pillars-installer':binary}),('profiles.tar.gz',{'profiles/lock.json':lock})]:
    with tarfile.open(assets/name,'w:gz') as a:
     for path,data in members.items():
      m=tarfile.TarInfo(path);m.size=len(data);m.mode=0o700 if path=='pillars-installer' else 0o600;a.addfile(m,io.BytesIO(data))
   sums=''.join(hashlib.sha256((assets/n).read_bytes()).hexdigest()+'  '+n+'\n' for n in ['pillars-installer-linux-amd64.tar.gz','profiles.tar.gz'])+hashlib.sha256(lock).hexdigest()+'  profiles/lock.json\n';(assets/'SHA256SUMS').write_text(sums)
   (tools/'uname').write_text('#!/bin/sh\ncase "$1" in -s) echo Linux;; -m) echo x86_64;; esac\n')
   (tools/'curl').write_text('#!/bin/sh\nwhile [ "$#" -gt 0 ]; do case "$1" in https://*) src=${1##*/};; -o) shift; out=$1;; esac; shift; done\ncp "$PILLARS_TEST_ASSETS/$src" "$out"\n')
   if sys.platform=='darwin':(tools/'sha256sum').write_text('#!/bin/sh\nexec /usr/bin/shasum -a 256 "$@"\n')
   for p in tools.iterdir():p.chmod(0o700)
   env=dict(os.environ,PATH=str(tools)+':'+os.environ['PATH'],PILLARS_TEST_ASSETS=str(assets),PILLARS_TEST_RECEIPT=str(r/'receipt'))
   def run(dest):return subprocess.run(['sh',str(HERE/'bootstrap.sh'),'--version','installer-vtest','--manifest-sha256',hashlib.sha256(sums.encode()).hexdigest(),'--destination',str(r/dest),'--','install','--kubeconfig','customer kube','--config','customer.json','--state-dir','private state','--approve'],env=env,capture_output=True)
   good=run('good');self.assertEqual(good.returncode,0,good.stderr.decode());self.assertIn('customer kube',(r/'receipt').read_text());(r/'receipt').unlink()
   (assets/'profiles.tar.gz').write_bytes(b'tampered');self.assertNotEqual(run('bad').returncode,0);self.assertFalse((r/'receipt').exists())
if __name__=='__main__':unittest.main()
