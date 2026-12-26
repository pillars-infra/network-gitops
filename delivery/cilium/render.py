from pathlib import Path
import json,hashlib,subprocess,yaml
import argparse
a=argparse.ArgumentParser();a.add_argument('--output',required=True);args=a.parse_args()
root=Path(args.output);root.mkdir(parents=True,exist_ok=True)
source=Path(__file__).resolve().parent;values=yaml.safe_load((source/'values.yaml').read_text());values['cni']={'chainingMode':'portmap'};values['cluster']['name']='pillars-customer';vf=root/'values.yaml';vf.write_text(yaml.safe_dump(values,sort_keys=False))
chart=source/'cilium-1.21.0-dev.tgz';expected='5eea9d46a5afb92d5ce8b6456b8288b39159fbfd4c4b71efc8a44116105a6147';assert hashlib.sha256(chart.read_bytes()).hexdigest()==expected
p=subprocess.run(['helm','template','cilium',str(chart),'--namespace','kube-system','--include-crds','--kube-version','1.36.4','-f',str(vf)],capture_output=True,text=True);assert p.returncode==0,p.stderr;(root/'rendered.yaml').write_text(p.stdout)
docs=[d for d in yaml.safe_load_all(p.stdout)if d];resources=[];bindings=[];images={}
def walk(obj,path='',cb=None):
 if isinstance(obj,dict):
  for k,v in obj.items():walk(v,path+'/'+str(k).replace('~','~0').replace('/','~1'),cb)
 elif isinstance(obj,list):
  for i,v in enumerate(obj):walk(v,path+'/'+str(i),cb)
 else:cb(obj,path)
for d in docs:
 md=d.setdefault('metadata',{});kind=d['kind'];ns=md.get('namespace','');rid='/'.join([d['apiVersion'],kind,ns,md['name']]);md.setdefault('labels',{})['infra.pillars.io/component']='cilium';md.setdefault('annotations',{})['infra.pillars.io/service-cidr']='__PILLARS_SERVICE_CIDR__'
 resources.append({'resourceId':rid,'ownership':'infra-managed','document':d,'retainOnUninstall':kind=='CustomResourceDefinition','stage':'pre'if kind=='CustomResourceDefinition'else'apply'})
 def cb(value,path):
  if path.endswith('/image')and isinstance(value,str):
   assert '@sha256:'in value,(rid,value)
   prefix,digest=value.split('@');repo=prefix.rsplit(':',1)[0]if ':'in prefix.rsplit('/',1)[-1]else prefix
   images[repo]=repo+'@'+digest
   node=d
   parts=path.split('/')[1:]
   for key in parts[:-1]:node=node[int(key)]if isinstance(node,list)else node[key.replace('~1','/').replace('~0','~')]
   node[parts[-1]]=repo+'@'+digest
  if value=='10.42.0.0/16':bindings.append({'input':'network.podCIDR','resourceId':rid,'jsonPointer':path,'expectedBase':value})
  elif value in ['127.0.0.1','6443'] and path.endswith('/value'):
   node=d
   for key in path.split('/')[1:-1]:node=node[int(key)]if isinstance(node,list)else node[key.replace('~1','/').replace('~0','~')]
   if node.get('name')in ['KUBERNETES_SERVICE_HOST','KUBERNETES_SERVICE_PORT']:
    bindings.append({'input':'network.apiServerHost'if node['name'].endswith('HOST')else'network.apiServerPort','resourceId':rid,'jsonPointer':path,'expectedBase':value})
  elif value=='__PILLARS_SERVICE_CIDR__':bindings.append({'input':'network.serviceCIDR','resourceId':rid,'jsonPointer':path,'expectedBase':value})
  elif path.endswith('/kube-proxy-replacement')and value=='false':bindings.append({'input':'network.kubeProxyReplacement','resourceId':rid,'jsonPointer':path,'expectedBase':value})
 walk(d,cb=cb)
checks=[{'kind':'daemonset-ready'if r['document']['kind']=='DaemonSet'else'deployment-ready','resourceId':r['resourceId'],'parameters':{},'timeoutSeconds':240}for r in resources if r['document']['kind']in['DaemonSet','Deployment']]
bundle={'schemaVersion':1,'componentId':'cilium','resources':resources,'bindings':bindings,'healthChecks':checks};b=(json.dumps(bundle,indent=2)+'\n').encode();(root/'cilium.bundle.json').write_bytes(b)
helm=Path(subprocess.check_output(['which','helm'],text=True).strip());meta={'chartSHA256':expected,'chartSourceCommit':subprocess.check_output(['git','-C',str(source.parent.parent),'rev-parse','HEAD'],text=True).strip(),'rendererVersion':subprocess.check_output(['helm','version','--short'],text=True).strip(),'rendererDigest':'sha256:'+hashlib.sha256(helm.read_bytes()).hexdigest(),'runtimeImages':images,'bundleSha256':'sha256:'+hashlib.sha256(b).hexdigest(),'resources':len(resources),'bindings':bindings,'note':'Cilium immutable development build already accepted on B; not a GA claim. serviceCIDR is target/precheck traceability, not a Cilium runtime CIDR override.'};(root/'provenance.json').write_text(json.dumps(meta,indent=2)+'\n');print(json.dumps({'resources':len(resources),'bindings':len(bindings),'images':images,'digest':meta['bundleSha256']},indent=2))
