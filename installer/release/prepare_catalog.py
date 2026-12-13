#!/usr/bin/env python3
"""Build-time only: validate customer delivery bundles and bind this build's task digest."""
import supplier_pins
import argparse, hashlib, json, pathlib, re, shutil
p=argparse.ArgumentParser();p.add_argument('--source',required=True);p.add_argument('--output',required=True);p.add_argument('--task-image',required=True);p.add_argument('--release',required=True);a=p.parse_args()
src=pathlib.Path(a.source).resolve();out=pathlib.Path(a.output)
assert re.fullmatch(r'ghcr\.io/pillars-infra/pillars-task@sha256:[0-9a-f]{64}',a.task_image),'task image must be the published multiarch digest'
lock=json.loads((src/'lock.json').read_text());assert lock['schemaVersion']==1 and lock.get('localOnly') is False,'public catalog required; no local-only fallback'
assert lock['taskImage']=='${PILLARS_TASK_IMAGE}','catalog must explicitly bind the same-source task image'
lock['taskImage']=a.task_image
template=json.loads((src/'source-lock.json').read_text())
template_release=template['candidate']
expected,_=supplier_pins.verify_locks(src,template,lock['components'],json.loads((supplier_pins.ROOT/'cli-lock.json').read_text()))
assert re.fullmatch(r'installer-v[a-zA-Z0-9._-]+',template_release),'invalid source template candidate'
lock['releaseId']=a.release
assert {'management','edge'} <= {x['profileId'] for x in lock['profiles']},'both full profiles are required'
assert re.fullmatch(r'installer-v[a-zA-Z0-9._-]+',a.release),'explicit candidate release required'
out.mkdir(parents=True,exist_ok=False)
seen=set()
for c in lock['components']:
 assert 'bundleFile' not in c,'public catalogs cannot depend on local bundleFile'
 if 'bundleUrl' not in c:
  assert c.get('builtin'),'component lacks public bundle URL or native task'
  continue
 match=re.fullmatch(r'https://github\.com/pillars-infra/network-gitops/releases/download/'+re.escape(template_release)+r'/([a-zA-Z0-9._-]+\.bundle\.json)',c['bundleUrl'])
 assert match,'bundle URL must name an immutable asset of this exact release'
 name=match.group(1);c['bundleUrl']='https://github.com/pillars-infra/network-gitops/releases/download/'+a.release+'/'+name;assert name not in seen,'duplicate public bundle asset';seen.add(name)
 f=src/name;assert f.is_file() and not f.is_symlink()
 b=f.read_bytes();assert c['bundleSha256']=='sha256:'+hashlib.sha256(b).hexdigest(),'bundle digest mismatch'
 v=json.loads(b);assert v['schemaVersion']==1
 images=set()
 def check(x):
  if isinstance(x,dict):
   for k,v in x.items():
    if k=='image':assert isinstance(v,str) and re.fullmatch(r'[^\s@]+@sha256:[0-9a-f]{64}',v),'unpinned image'
    if k=='image':images.add(v)
    check(v)
  elif isinstance(x,list):
   for v in x:check(v)
  elif isinstance(x,str):assert 'pillars-local' not in x,'local test image forbidden'
 check(v);supplier_pins.verify_images(c["componentId"],images,expected);shutil.copyfile(f,out/name)
(out/'lock.json').write_text(json.dumps(lock,indent=2)+'\n')
