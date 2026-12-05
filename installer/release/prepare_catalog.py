#!/usr/bin/env python3
"""Build-time only: validate customer delivery bundles and bind this build's task digest."""
import argparse, hashlib, json, pathlib, re, shutil
p=argparse.ArgumentParser();p.add_argument('--source',required=True);p.add_argument('--output',required=True);p.add_argument('--task-image',required=True);a=p.parse_args()
src=pathlib.Path(a.source).resolve();out=pathlib.Path(a.output)
assert re.fullmatch(r'ghcr\.io/pillars-infra/pillars-task@sha256:[0-9a-f]{64}',a.task_image),'task image must be the published multiarch digest'
lock=json.loads((src/'lock.json').read_text());assert lock['schemaVersion']==1 and lock.get('localOnly') is False,'public catalog required; no local-only fallback'
assert lock['taskImage']=='${PILLARS_TASK_IMAGE}','catalog must explicitly bind the same-source task image'
lock['taskImage']=a.task_image
assert {'management','edge'} <= {x['profileId'] for x in lock['profiles']},'both full profiles are required'
out.mkdir(parents=True,exist_ok=False)
for c in lock['components']:
 if 'bundleFile' not in c:continue
 name=c['bundleFile'];assert pathlib.PurePosixPath(name).name==name and name.endswith('.bundle.json'),'only flat checked bundle names allowed'
 f=src/name;assert f.is_file() and not f.is_symlink()
 b=f.read_bytes();assert c['bundleSha256']=='sha256:'+hashlib.sha256(b).hexdigest(),'bundle digest mismatch'
 v=json.loads(b);assert v['schemaVersion']==1
 def check(x):
  if isinstance(x,dict):
   for k,v in x.items():
    if k=='image':assert isinstance(v,str) and re.fullmatch(r'[^\s@]+@sha256:[0-9a-f]{64}',v),'unpinned image'
    check(v)
  elif isinstance(x,list):
   for v in x:check(v)
  elif isinstance(x,str):assert 'pillars-local' not in x,'local test image forbidden'
 check(v);shutil.copyfile(f,out/name)
(out/'lock.json').write_text(json.dumps(lock,indent=2)+'\n')
