#!/usr/bin/env python3
"""Release trust-boundary regression; no cluster or network writes."""
import hashlib,io,json,os,pathlib,re,subprocess,tarfile,tempfile,unittest,sys
HERE=pathlib.Path(__file__).resolve().parent
class Release(unittest.TestCase):
 def test_catalog_gate(self):
  import shutil
  with tempfile.TemporaryDirectory() as t:
   root=pathlib.Path(t)
   src=root/'src'
   shutil.copytree(HERE/'catalog-source',src)
   lock=json.loads((src/'lock.json').read_text())
   def call(name):
    (src/'lock.json').write_text(json.dumps(lock))
    return subprocess.run(['python3',str(HERE/'prepare_catalog.py'),'--release','installer-vtest',
       '--source',str(src),'--output',str(root/name),'--task-image',
       'ghcr.io/pillars-infra/pillars-task@sha256:'+'b'*64],capture_output=True)
   self.assertEqual(call('good').returncode,0)
   entry=next(c for c in lock['components'] if c['componentId']=='publicedge-api')
   url=entry['bundleUrl']
   entry['bundleUrl']='https://example.invalid/publicedge-api.bundle.json'
   self.assertNotEqual(call('wrong-url').returncode,0)
   entry['bundleUrl']=url
   bundle=src/'publicedge-api.bundle.json'
   original=bundle.read_bytes()
   bundle.write_bytes(b'tampered')
   self.assertNotEqual(call('wrong-bytes').returncode,0)
   supplier=json.loads((src/'source-lock.json').read_text())['componentSources']
   images=next(x['images'] for x in supplier if x['repository'].endswith('/public-edge-manager'))
   replacement=original.replace(images['api'].encode(),images['runtime'].encode())
   bundle.write_bytes(replacement)
   digest=entry['bundleSha256']
   entry['bundleSha256']='sha256:'+hashlib.sha256(replacement).hexdigest()
   self.assertIn(b'image does not match supplier manifest',call('substitution').stderr)
   bundle.write_bytes(original)
   entry['bundleSha256']=digest
   lock['localOnly']=True
   self.assertNotEqual(call('bad').returncode,0)
   self.assertFalse((root/'bad').exists())
   lock['localOnly']=False
   (src/'source-lock.json').unlink()
   self.assertNotEqual(call('missing-source').returncode,0)

 def test_supplier_manifest_boundaries(self):
  import supplier_pins,copy
  src=HERE/'catalog-source'
  template=json.loads((src/'source-lock.json').read_text())
  components=json.loads((src/'lock.json').read_text())['components']
  cli=json.loads((HERE/'cli-lock.json').read_text())
  _,verified=supplier_pins.verify_locks(src,template,components,cli)
  self.assertEqual(len(verified),5)
  for change in (dict(manifestSHA256='0'*64),dict(repository='https://github.com/other/among-clusters'),
                 dict(sourceCommit='a'*40),dict(manifestURL='https://example.invalid/'),
                 dict(images={}),dict(release='../other')):
   with self.subTest(change=change),self.assertRaises(ValueError):
    modified=copy.deepcopy(template)
    modified['componentSources'][0].update(change)
    supplier_pins.verify_locks(src,modified,components,cli)
  with self.assertRaises(ValueError):
   supplier_pins.verify_locks(src,template,components[1:]+components[2:3],cli)
  cli['tools'][0]['platforms']['arm64']['sha256']='0'*64
  with self.assertRaisesRegex(ValueError,'CLI asset mismatch'):
   supplier_pins.verify_locks(src,template,components,cli)
 def test_outside_computers_takes_every_answer_and_keeps_its_register(self):
  src=HERE/'catalog-source';lock=json.loads((src/'lock.json').read_text());bundle=json.loads((src/'edge-node.bundle.json').read_text())
  profile,=[p for p in lock['profiles'] if p['profileId']=='outside-computers']
  settings=set(profile['settingsSchema']['required']);self.assertEqual(settings,set(profile['settingsSchema']['properties']))
  resources={r['resourceId']:r for r in bundle['resources']};used=set()
  for binding in bundle['bindings']:
   *path,last=[part.replace('~1','/').replace('~0','~') for part in binding['jsonPointer'].split('/')[1:]]
   node=resources[binding['resourceId']]['document']
   for part in path:node=node[int(part)] if isinstance(node,list) else node[part]
   key=int(last) if isinstance(node,list) else last;self.assertEqual(node[key],binding['expectedBase'])
   template=binding.get('template','${'+binding['input']+'}');used|=set(re.findall(r'\$\{([^}]+)\}',template));node[key]=re.sub(r'\$\{[^}]+\}','answer',template)
  self.assertEqual(used,settings|{'installation.namespace'})
  for resource in bundle['resources']:self.assertNotRegex(json.dumps(resource['document']),'placeholder|192\\.0\\.2\\.|pillars-system')
  kept={r['document']['kind'] for r in bundle['resources'] if r['retainOnUninstall']};self.assertEqual(kept,{'Namespace','PersistentVolumeClaim'})
  self.assertNotIn('Secret',{r['document']['kind'] for r in bundle['resources']})
 def test_bootstrap_verified_download_and_tamper_rejection(self):
  with tempfile.TemporaryDirectory() as t:
   r=pathlib.Path(t);assets=r/'assets';assets.mkdir();tools=r/'tools';tools.mkdir()
   binary=b'#!/bin/sh\nprintf "%s\\n" "$@" > "$PILLARS_TEST_RECEIPT"\n'
   lock=b'{"localOnly":false}';bundle=b'fixture component bundle'
   for name,members in [('pillars-installer-linux-amd64.tar.gz',{'pillars-installer':binary}),('profiles.tar.gz',{'profiles/lock.json':lock,'profiles/x.bundle.json':bundle})]:
    with tarfile.open(assets/name,'w:gz') as a:
     for path,data in members.items():
      m=tarfile.TarInfo(path);m.size=len(data);m.mode=0o700 if path=='pillars-installer' else 0o600;a.addfile(m,io.BytesIO(data))
   sums=''.join(hashlib.sha256((assets/n).read_bytes()).hexdigest()+'  '+n+'\n' for n in ['pillars-installer-linux-amd64.tar.gz','profiles.tar.gz'])+hashlib.sha256(lock).hexdigest()+'  profiles/lock.json\n'+hashlib.sha256(bundle).hexdigest()+'  x.bundle.json\n';(assets/'SHA256SUMS').write_text(sums)
   (tools/'uname').write_text('#!/bin/sh\ncase "$1" in -s) echo Linux;; -m) echo x86_64;; esac\n')
   (tools/'curl').write_text('#!/bin/sh\nwhile [ "$#" -gt 0 ]; do case "$1" in https://*) src=${1##*/};; -o) shift; out=$1;; esac; shift; done\ncp "$PILLARS_TEST_ASSETS/$src" "$out"\n')
   if sys.platform=='darwin':(tools/'sha256sum').write_text('#!/bin/sh\nexec /usr/bin/shasum -a 256 "$@"\n')
   for p in tools.iterdir():p.chmod(0o700)
   env=dict(os.environ,PATH=str(tools)+':'+os.environ['PATH'],PILLARS_TEST_ASSETS=str(assets),PILLARS_TEST_RECEIPT=str(r/'receipt'))
   def run(dest):return subprocess.run(['sh',str(HERE/'bootstrap.sh'),'--version','installer-vtest','--manifest-sha256',hashlib.sha256(sums.encode()).hexdigest(),'--destination',str(r/dest),'--','install','--kubeconfig','customer kube','--config','customer.json','--state-dir','private state','--approve'],env=env,capture_output=True)
   good=run('good');self.assertEqual(good.returncode,0,good.stderr.decode());self.assertIn('customer kube',(r/'receipt').read_text());self.assertEqual((r/'good/bundle-cache'/(hashlib.sha256(bundle).hexdigest()+'.bundle.json')).read_bytes(),bundle);(r/'receipt').unlink()
   (assets/'profiles.tar.gz').write_bytes(b'tampered');self.assertNotEqual(run('bad').returncode,0);self.assertFalse((r/'receipt').exists())
 def test_rebinds_only_reviewed_template_release_and_preserves_source(self):
  src=HERE/'catalog-source';before={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in src.iterdir() if p.is_file()}
  with tempfile.TemporaryDirectory() as directory:
   out=pathlib.Path(directory)/'profiles';tag='installer-v0.1.0-candidate.2'
   run=subprocess.run(['python3',str(HERE/'prepare_catalog.py'),'--release',tag,'--source',str(src),'--output',str(out),'--task-image','ghcr.io/pillars-infra/pillars-task@sha256:'+'b'*64],capture_output=True)
   self.assertEqual(run.returncode,0,run.stderr.decode());lock=json.loads((out/'lock.json').read_text());self.assertEqual(lock['releaseId'],tag)
   self.assertTrue(all('/'+tag+'/' in c['bundleUrl'] for c in lock['components'] if 'bundleUrl' in c))
  self.assertEqual(before,{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in src.iterdir() if p.is_file()})
 def test_release_metadata_requires_all_six_native_assets_and_consistent_catalog(self):
  import importlib.util
  spec=importlib.util.spec_from_file_location('candidate_release_metadata',HERE/'release_metadata.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
  with tempfile.TemporaryDirectory() as directory:
   root=pathlib.Path(directory);tag='installer-v0.1.0-candidate.2';source='c'*40
   for program in module.PROGRAMS:
    for arch in module.ARCHITECTURES:
     header=bytearray(64);header[:6]=b'\x7fELF\x02\x01';header[18:20]=({'amd64':62,'arm64':183}[arch]).to_bytes(2,'little')
     with tarfile.open(root/('pillars-'+program+'-linux-'+arch+'.tar.gz'),'w:gz') as archive:
      for name,data in [('pillars-'+program,bytes(header)),('LICENSE',b'license')]:
       member=tarfile.TarInfo(name);member.size=len(data);archive.addfile(member,io.BytesIO(data))
   for program,digest in [('installer','a'),('task','b')]: (root/(program+'.digest')).write_text('sha256:'+digest*64)
   (root/'profiles').mkdir();lock={'releaseId':tag,'taskImage':'ghcr.io/pillars-infra/pillars-task@sha256:'+'b'*64,'localOnly':False}
   (root/'profiles/lock.json').write_text(json.dumps(lock));(root/'profiles/x.bundle.json').write_bytes(b'fixture bundle')
   with tarfile.open(root/'profiles.tar.gz','w:gz') as archive:
    for path in (root/'profiles').iterdir(): archive.add(path,arcname='profiles/'+path.name)
   for name in ['bootstrap.sh','installer.openapi.json','LICENSE','prepare-adoption-artifact.py','CUSTOMER.md','API_IDENTITIES.md']: (root/name).write_text('fixture '+name)
   import prepare_clis
   cli_lock=(HERE/'cli-lock.json').read_bytes();(root/'component-cli-lock.json').write_bytes(cli_lock);(root/'cli-install.sh').write_text(prepare_clis.render(json.loads(cli_lock)))
   template=root/'source-lock.json';template.write_text(json.dumps({'candidate':'installer-v0.1.0-candidate.1','installerCoreCommit':'d'*40,'componentSources':[]}));original=template.read_bytes()
   result=module.write_metadata(root,tag,source,template)
   self.assertEqual(len(result['nativeAssets']),6);self.assertEqual(result['adoptionProfile'],'legacy-adoption');self.assertEqual(template.read_bytes(),original)
   derived=json.loads((root/'catalog-source.json').read_text());self.assertEqual(derived['candidate'],tag);self.assertEqual(derived['installerCoreCommit'],source)
   sums=(root/'SHA256SUMS').read_text();self.assertIn('pillars-adoption-linux-amd64.tar.gz',sums);self.assertIn('pillars-adoption-linux-arm64.tar.gz',sums);self.assertIn('prepare-adoption-artifact.py',sums)
   arm=root/'pillars-adoption-linux-arm64.tar.gz';original_arm=arm.read_bytes()
   header=bytearray(64);header[:6]=b'\x7fELF\x02\x01';header[18:20]=(62).to_bytes(2,'little')
   with tarfile.open(arm,'w:gz') as archive:
    for name,data in [('pillars-adoption',bytes(header)),('LICENSE',b'license')]:
     member=tarfile.TarInfo(name);member.size=len(data);archive.addfile(member,io.BytesIO(data))
   with self.assertRaisesRegex(ValueError,'architecture mismatch'):module.write_metadata(root,tag,source,template)
   arm.write_bytes(original_arm)
   (root/'profiles/lock.json').write_text(json.dumps({**lock,'releaseId':'wrong'}))
   with self.assertRaises(ValueError):module.write_metadata(root,tag,source,template)
   (root/'profiles/lock.json').write_text(json.dumps(lock));(root/'pillars-adoption-linux-arm64.tar.gz').unlink()
   with self.assertRaises(FileNotFoundError):module.write_metadata(root,tag,source,template)
 def test_adoption_bootstrap_requires_plan_digest_and_never_fetches_installer(self):
  with tempfile.TemporaryDirectory() as directory:
   root=pathlib.Path(directory);assets=root/'assets';assets.mkdir();tools=root/'tools';tools.mkdir();binary=b'#!/bin/sh\nprintf "%s\\n" "$@" > "$PILLARS_TEST_RECEIPT"\n'
   name='pillars-adoption-linux-amd64.tar.gz'
   with tarfile.open(assets/name,'w:gz') as archive:
    member=tarfile.TarInfo('pillars-adoption');member.size=len(binary);member.mode=0o700;archive.addfile(member,io.BytesIO(binary))
   sums=hashlib.sha256((assets/name).read_bytes()).hexdigest()+'  '+name+'\n';(assets/'SHA256SUMS').write_text(sums)
   (tools/'uname').write_text('#!/bin/sh\ncase "$1" in -s) echo Linux;; -m) echo x86_64;; esac\n')
   (tools/'curl').write_text('#!/bin/sh\nwhile [ "$#" -gt 0 ]; do case "$1" in https://*) src=${1##*/};; -o) shift; out=$1;; esac; shift; done\nprintf "%s\\n" "$src" >> "$PILLARS_TEST_DOWNLOADS"\ncp "$PILLARS_TEST_ASSETS/$src" "$out"\n')
   if sys.platform=='darwin':(tools/'sha256sum').write_text('#!/bin/sh\nexec /usr/bin/shasum -a 256 "$@"\n')
   for path in tools.iterdir():path.chmod(0o700)
   env=dict(os.environ,PATH=str(tools)+':'+os.environ['PATH'],PILLARS_TEST_ASSETS=str(assets),PILLARS_TEST_RECEIPT=str(root/'receipt'),PILLARS_TEST_DOWNLOADS=str(root/'downloads'))
   def run(destination,phase,extra=()):return subprocess.run(['sh',str(HERE/'bootstrap.sh'),'--version','installer-vtest','--manifest-sha256',hashlib.sha256(sums.encode()).hexdigest(),'--destination',str(root/destination),'--program','adoption','--',phase,'--kubeconfig','own identity','--config','own config','--state-dir','own state','--receipt','own receipt',*extra],env=env,capture_output=True)
   result=run('plan','plan');self.assertEqual(result.returncode,0,result.stderr.decode());self.assertIn('own identity',(root/'receipt').read_text())
   self.assertNotIn('pillars-installer',(root/'downloads').read_text());self.assertNotIn('profiles.tar.gz',(root/'downloads').read_text());(root/'receipt').unlink()
   self.assertNotEqual(run('missing-approval','reconcile').returncode,0);self.assertFalse((root/'receipt').exists())
   self.assertNotEqual(run('bad-digest','reconcile',['--approve','--expect-digest','bad']).returncode,0)
   self.assertNotEqual(run('approved-plan','plan',['--approve']).returncode,0)
   approved=run('reconcile','reconcile',['--approve','--expect-digest','a'*64]);self.assertEqual(approved.returncode,0,approved.stderr.decode());self.assertIn('reconcile',(root/'receipt').read_text());(root/'receipt').unlink()
   (assets/name).write_bytes(b'tampered');self.assertNotEqual(run('tampered','plan').returncode,0);self.assertFalse((root/'receipt').exists())
   with tarfile.open(assets/name,'w:gz') as archive:
    member=tarfile.TarInfo('pillars-adoption');member.type=tarfile.SYMTYPE;member.linkname='/etc/passwd';archive.addfile(member)
   sums=hashlib.sha256((assets/name).read_bytes()).hexdigest()+'  '+name+'\n';(assets/'SHA256SUMS').write_text(sums)
   self.assertNotEqual(run('symlink','plan').returncode,0);self.assertFalse((root/'receipt').exists())

 def test_owner_cli_helper_installs_exact_three_and_rejects_tampering(self):
  import copy,prepare_clis
  with tempfile.TemporaryDirectory() as directory:
   root=pathlib.Path(directory);assets=root/'assets';assets.mkdir();tools=root/'tools';tools.mkdir()
   lock=copy.deepcopy(json.loads((HERE/'cli-lock.json').read_text()))
   for tool in lock['tools']:
    files=assets/tool['name'];files.mkdir();binary=('#!/bin/sh\nprintf "%s\\n" '+tool['name']+' >> "$PILLARS_TEST_LOG"\n').encode();license=(tool['name']+' license').encode();(files/'LICENSE').write_bytes(license);tool['licenseSHA256']=hashlib.sha256(license).hexdigest()
    for arch,item in tool['platforms'].items():(files/item['asset']).write_bytes(binary);item['sha256']=hashlib.sha256(binary).hexdigest()
   script=root/'cli-install.sh';script.write_text(prepare_clis.render(lock))
   (tools/'uname').write_text('#!/bin/sh\ncase "$1" in -s) echo Linux;; -m) echo x86_64;; esac\n')
   (tools/'curl').write_text('#!/bin/sh\nwhile [ "$#" -gt 0 ]; do case "$1" in https://*) url=$1;; -o) shift; out=$1;; esac; shift; done\ncase "$url" in */advanced-fabrics-core/*) name=fabricctl;; */public-edge-manager/*) name=edgectl;; */among-clusters/*) name=among;; *) exit 1;; esac\ncp "$PILLARS_TEST_ASSETS/$name/${url##*/}" "$out"\n')
   if sys.platform=='darwin':(tools/'sha256sum').write_text('#!/bin/sh\nexec /usr/bin/shasum -a 256 "$@"\n')
   for path in tools.iterdir():path.chmod(0o700)
   env=dict(os.environ,PATH=str(tools)+':'+os.environ['PATH'],PILLARS_TEST_ASSETS=str(assets),PILLARS_TEST_LOG=str(root/'executed'))
   result=subprocess.run(['sh',str(script),'--destination',str(root/'bin')],env=env,capture_output=True);self.assertEqual(result.returncode,0,result.stderr.decode());self.assertEqual(set((root/'executed').read_text().splitlines()),{'fabricctl','edgectl','among'})
   (root/'executed').unlink();(assets/'fabricctl/fabricctl-linux-amd64').write_bytes(b'tampered')
   result=subprocess.run(['sh',str(script),'--destination',str(root/'bad')],env=env,capture_output=True);self.assertNotEqual(result.returncode,0);self.assertFalse((root/'executed').exists())
   lock['tools'][0]['release']='latest'
   with self.assertRaises(ValueError):prepare_clis.render(lock)
if __name__=='__main__':unittest.main()
