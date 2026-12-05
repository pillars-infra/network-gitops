#!/usr/bin/env python3
"""Fetch immutable owner chart assets for network profile composition, never build owner binaries."""
import argparse,hashlib,io,json,pathlib,re,tarfile,urllib.request,urllib.parse
OWNERS={'publicedge':'public-edge-manager','fabric':'advanced-fabrics-core','among':'among-clusters'}
IMAGE_KEYS={'publicedge':{'api':'publicedge-api','runtime':'publicedge-runtime'},'fabric':{'api':'fabric-api'},'among':{'api':'among-api','runtime':'among-runtime'}}
def manifest_images(owner,manifest):
 result={}
 for kind,key in IMAGE_KEYS[owner].items():
  value=manifest['images'][kind];repo=OWNERS[owner]+('-api'if kind=='api'else'');assert re.fullmatch(r'ghcr\.io/pillars-infra/'+re.escape(repo)+r'@sha256:[0-9a-f]{64}',value),'owner image reference invalid';result[key]=value
 return result
def validate_image_pins(trusted,requested):
 assert set(trusted)=={'publicedge-api','publicedge-runtime','fabric-api','among-api','among-runtime'},'five owner manifest pins required'
 assert trusted==requested,'public image pins differ from verified owner release manifests'
def fetch(url,limit=32*1024*1024):
 u=urllib.parse.urlparse(url)
 assert u.scheme=='https' and not u.username and not u.password and not u.fragment,'trusted HTTPS artifact required'
 with urllib.request.urlopen(url,timeout=30)as r:
  assert urllib.parse.urlparse(r.url).scheme=='https'
  b=r.read(limit+1);assert len(b)<=limit,'artifact size limit';return b
def sha(b):return hashlib.sha256(b).hexdigest()
def extract(blob,dest):
 with tarfile.open(fileobj=io.BytesIO(blob),mode='r:gz')as t:
  members=t.getmembers();roots={pathlib.PurePosixPath(m.name).parts[0]for m in members};assert len(roots)==1,'single chart root required'
  root=next(iter(roots));total=0;planned=[]
  for m in members:
   p=pathlib.PurePosixPath(m.name);assert not p.is_absolute() and '..'not in p.parts and not m.issym() and not m.islnk(),'unsafe chart member'
   assert m.isdir()or m.isfile(),'unsupported chart member'
   rel=pathlib.PurePosixPath(*p.parts[1:]);total+=m.size;assert m.size<=32*1024*1024 and total<=64*1024*1024
   if len(p.parts)>1:planned.append((m,rel))
  dest.mkdir(parents=True,exist_ok=True)
  for m,rel in planned:
   p=dest.joinpath(*rel.parts)
   if m.isdir():p.mkdir(parents=True,exist_ok=True)
   else:
    p.parent.mkdir(parents=True,exist_ok=True)
    body=t.extractfile(m).read()
    if p.exists():assert p.is_file() and p.read_bytes()==body,'conflicting embedded/standalone chart content'
    else:
     with p.open('xb')as f:f.write(body)
  assert (dest/'Chart.yaml').is_file(),'chart metadata absent'
  return root
def main():
 p=argparse.ArgumentParser();p.add_argument('--lock',required=True);p.add_argument('--output',required=True);a=p.parse_args();lock=json.loads(pathlib.Path(a.lock).read_text());out=pathlib.Path(a.output);out.mkdir(parents=True,exist_ok=False);rows=[];images={}
 for row in lock['charts']:
  owner=row['owner'];assert owner in OWNERS;repo='pillars-infra/'+OWNERS[owner];tag=row['releaseTag'];assert tag.startswith('api-v') and all(c.isalnum()or c in '._-'for c in tag)
  base='https://github.com/'+repo+'/releases/download/'+tag
  raw=fetch(base+'/delivery-manifest.json',2*1024*1024);assert sha(raw)==row['manifestSHA256'],'owner manifest hash mismatch';manifest=json.loads(raw);assert manifest['sourceCommit']==row['sourceCommit'];pins=manifest_images(owner,manifest)
  for key,value in pins.items():
   assert key not in images or images[key]==value,'owner image manifest changed during fetch';images[key]=value
  asset=row['asset'];assert pathlib.PurePosixPath(asset).name==asset and asset.endswith('.tgz');blob=fetch(base+'/'+asset);assert manifest['files'][asset]=='sha256:'+sha(blob),'owner chart asset hash mismatch'
  rel=pathlib.PurePosixPath(row['destination']);assert not rel.is_absolute()and '..'not in rel.parts and rel.parts[0]==owner,'chart destination escapes owner'
  root=extract(blob,out.joinpath(*rel.parts));rows.append(row|{'repository':repo,'manifestURL':base+'/delivery-manifest.json','assetURL':base+'/'+asset,'assetSHA256':sha(blob),'chartRoot':root})
 for row in rows:
  chart=out/row['destination'];files={str(f.relative_to(chart)):sha(f.read_bytes())for f in chart.rglob('*')if f.is_file()and 'charts'not in f.relative_to(chart).parts};row['chartTreeSHA256']=sha(json.dumps(files,sort_keys=True).encode())
 (out/'artifact-inputs.json').write_text(json.dumps({'schemaVersion':1,'charts':rows,'images':images},indent=2)+'\n')
 print(json.dumps({'source':'verified owner release charts','charts':len(rows),'output':str(out)}))
if __name__=='__main__':main()
