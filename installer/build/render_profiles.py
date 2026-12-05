#!/usr/bin/env python3
"""Build-time Helm renderer. Product runtime consumes pinned JSON with Rust only."""
import argparse,hashlib,json,pathlib,subprocess,tarfile,re
import yaml
from fetch_component_charts import validate_image_pins
p=argparse.ArgumentParser();p.add_argument('--sources',required=True);p.add_argument('--output',required=True);p.add_argument('--cilium-bundle',required=True);p.add_argument('--task-image',default='');p.add_argument('--image-lock');p.add_argument('--public',action='store_true');p.add_argument('--bundle-base-url');p.add_argument('--artifact-inputs');a=p.parse_args();src=pathlib.Path(a.sources);out=pathlib.Path(a.output);out.mkdir(parents=True,exist_ok=True)
NS='pillars-system';components=[];helm=pathlib.Path(subprocess.check_output(['which','helm'],text=True).strip()).resolve();renderer={'version':subprocess.check_output(['helm','version','--short'],text=True).strip(),'sha256':'sha256:'+hashlib.sha256(helm.read_bytes()).hexdigest()}
images={'publicedge-runtime':'docker.io/pillars-local/publicedge-runtime@sha256:a00b2c14f5e3d3a4efd535d910581a90104d8a90ba4f64f5a893845dc35d8958','publicedge-api':'docker.io/pillars-local/publicedge-api@sha256:6e1c553b791d8307f223d43b0205c762f2a84ae00466a2f5fcd8be46831be810','fabric-api':'docker.io/pillars-local/fabric-api@sha256:960eb199cb7cbbf75c022b29dd9c13b2b113d0015e051fecd5f3a63857191866','among-api':'docker.io/pillars-local/among-api@sha256:5c8a6c96e4d9c3cb6f0c447ed01105fb20891e0ca78803f6048f6c1a7c4a8341','among-runtime':'docker.io/pillars-local/among-runtime@sha256:bde35d4b7f4722e59e9a27bd28e74a00f7c44fda9aae78d6121ff81ac3af1719'}
if a.image_lock:
 supplied=json.loads(pathlib.Path(a.image_lock).read_text());assert set(supplied)==set(images),'image lock must contain exactly the five declared products';images=supplied
artifact_inputs=json.loads(pathlib.Path(a.artifact_inputs).read_text()) if a.artifact_inputs else None
if a.public:
 assert artifact_inputs and artifact_inputs['schemaVersion']==1,'public composition requires verified owner chart artifact inputs, not source checkouts'
 validate_image_pins(artifact_inputs.get('images',{}),images)
 from urllib.parse import urlparse
 u=urlparse(a.bundle_base_url or '');assert u.scheme=='https' and u.netloc and not u.username and not u.password and not u.query and not u.fragment,'public immutable bundle HTTPS base URL required'
 assert a.image_lock,'public image lock required'
 assert all(isinstance(v,str) and re.fullmatch(r'ghcr\.io/pillars-infra/[a-z0-9._/-]+@sha256:[0-9a-f]{64}',v) for v in images.values()),'public products require pinned public product image digests'
 assert a.task_image=='${PILLARS_TASK_IMAGE}' or (a.task_image.startswith('ghcr.io/pillars-infra/') and '@sha256:' in a.task_image),'public task must use workflow placeholder or public digest'
MARKERS={'pillars-authority-placeholder.invalid.':'publicedge.nameserver',NS:'installation.namespace','pillars-cluster-placeholder':'cluster.id','pillars-tenant-placeholder':'among.tenant','pillars-trust-placeholder.invalid':'among.trustDomain','https://among-clusters-hub.pillars-system.svc:443':'among.hubURL'}
cluster_kinds={'Namespace','Node','ClusterRole','ClusterRoleBinding','CustomResourceDefinition','AdvancedFabric','NetworkPathAssessment','NetworkIntervention','NetworkObservationEpisode','NetworkTradeoffEstimate','TradeoffTriangle','StorageClass','PersistentVolume'}
def ptr(parts):return '/'+ '/'.join(str(x).replace('~','~0').replace('/','~1') for x in parts)
def source(chart):
 files={str(x.relative_to(chart)):hashlib.sha256(x.read_bytes()).hexdigest() for x in chart.rglob('*') if x.is_file() and 'charts' not in x.relative_to(chart).parts}
 if artifact_inputs:
  rel=str(chart.resolve().relative_to(src.resolve()));entry=next((x for x in artifact_inputs['charts'] if x['destination']==rel),None);assert entry,'chart lacks owner artifact provenance';assert entry['chartTreeSHA256']==hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest(),'extracted owner chart changed after verification';return {'chartPath':rel,'sourceCommit':entry['sourceCommit'],'sourceArtifact':entry,'treeSha256':'sha256:'+hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest(),'renderer':renderer,'imageScope':'public owner release artifact input'}
 root=next(x for x in [chart,*chart.parents] if (x/'.git').exists());commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=root,text=True).strip();return {'chartPath':str(chart.relative_to(root)),'sourceCommit':commit,'treeSha256':'sha256:'+hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest(),'renderer':renderer,'imageScope':'local-only: source checkout; not public artifact provenance'}
def render(cid,repo,chart,values,requires,release=None):
 vf=out/(cid+'.values.json');vf.write_text(json.dumps(values,indent=2));chart=src/repo/chart
 raw=subprocess.check_output(['helm','template',release or cid,str(chart),'-n',NS,'-f',str(vf),'--include-crds']);(out/(cid+'.rendered.yaml')).write_bytes(raw);docs=[x for x in yaml.safe_load_all(raw) if x];resources=[];bindings=[];checks=[];dropped=[]
 for d in docs:
  kind=d['kind'];m=d['metadata'];name=m['name'];hook=m.get('annotations',{}).get('helm.sh/hook','')
  if hook:
   if 'test' in hook:dropped.append({'kind':kind,'name':name,'reason':'Helm test hook replaced by explicit native consumer verification'});continue
   raise ValueError((cid,'unsupported non-test Helm hook',hook,name))
  if cid=='publicedge-runtime' and (name.startswith('public-edge-manager-cli')):dropped.append({'kind':kind,'name':name,'reason':'legacy CLI excluded; native Rust API/HTTP CLI used'});continue
  if kind=='Secret':raise ValueError((cid,'Secret generation must use native init-once identity task',name))
  if kind not in cluster_kinds:m.setdefault('namespace',NS)
  for key in list(m.get('annotations',{})):
   if key.startswith('meta.helm.sh/') or key=='helm.sh/resource-policy':m['annotations'].pop(key)
  if m.get('labels',{}).get('app.kubernetes.io/managed-by')=='Helm':m['labels']['app.kubernetes.io/managed-by']='pillars-infra'
  rid=d['apiVersion']+'/'+kind+'/'+m.get('namespace','')+'/'+name
  own='shared-crd' if kind=='CustomResourceDefinition' else 'init-once' if kind=='AdvancedFabric' else 'init-once' if kind=='ConfigMap' and name in ['public-edge-runtime','among-clusters-service-routes','among-clusters-gateway-routes'] else 'infra-managed'
  res={'resourceId':rid,'ownership':own,'stage':'crd' if kind=='CustomResourceDefinition' else 'apply','retainOnUninstall':own in ['shared-crd','init-once'],'document':d};resources.append(res)
  def walk(v,path=[]):
   if isinstance(v,dict):
    for k,x in v.items():walk(x,path+[k])
   elif isinstance(v,list):
    for k,x in enumerate(v):walk(x,path+[k])
   elif isinstance(v,str):
    if v=='pillars-node-placeholder' and path[-2:]==['nodes',0]:return
    matches=[(mark,key) for mark,key in MARKERS.items() if mark in v]
    if matches:
     # Longest literal first prevents a namespace substring masking the full Hub endpoint.
     exact=next(((mark,key) for mark,key in sorted(matches,key=lambda x:-len(x[0])) if mark==v),None)
     if exact:bindings.append({'input':exact[1],'resourceId':rid,'jsonPointer':ptr(path),'expectedBase':v})
     else:
      template=v
      for mark,key in sorted(matches,key=lambda x:-len(x[0])):template=template.replace(mark,'${'+key+'}')
      bindings.append({'input':matches[0][1],'resourceId':rid,'jsonPointer':ptr(path),'expectedBase':v,'template':template})
  walk(d)
  if kind=='AdvancedFabric':bindings.append({'input':'cluster.nodes','resourceId':rid,'jsonPointer':'/spec/nodes','expectedBase':d['spec']['nodes']})
  if cid=='publicedge-runtime' and kind=='DaemonSet':bindings.append({'input':'cluster.publicEdgeAffinity','resourceId':rid,'jsonPointer':'/spec/template/spec/affinity','expectedBase':d['spec']['template']['spec']['affinity']})
  if kind in ['Deployment','DaemonSet']:checks.append({'kind':'deployment-ready' if kind=='Deployment' else 'daemonset-ready','resourceId':rid,'timeoutSeconds':240})
 if cid=='publicedge-runtime':
  d={'apiVersion':'v1','kind':'Service','metadata':{'name':'publicedge-runtime','namespace':NS},'spec':{'selector':{'app.kubernetes.io/name':'public-edge-manager'},'ports':[{'name':'dns-udp','protocol':'UDP','port':53,'targetPort':53},{'name':'dns-tcp','protocol':'TCP','port':53,'targetPort':53},{'name':'http','port':8080,'targetPort':8080}]}};rid='v1/Service/'+NS+'/publicedge-runtime';resources.append({'resourceId':rid,'ownership':'infra-managed','stage':'apply','retainOnUninstall':False,'document':d});bindings.append({'input':'installation.namespace','resourceId':rid,'jsonPointer':'/metadata/namespace','expectedBase':NS})
 bundle={'schemaVersion':1,'componentId':cid,'resources':resources,'bindings':bindings,'healthChecks':checks,'excludedHelmResources':dropped};data=(json.dumps(bundle,indent=2)+'\n').encode();bf=out/(cid+'.bundle.json');bf.write_bytes(data);components.append({'componentId':cid,'requires':requires,'bundleFile':bf.name,'bundleSha256':'sha256:'+hashlib.sha256(data).hexdigest(),'source':source(chart)})
def img(key):
 r,d=images[key].split('@');return {'repository':r,'digest':d,'pullPolicy':'IfNotPresent'}
def builtin(cid,requires):components.append({'componentId':cid,'requires':requires,'builtin':cid,'source':{'implementation':'native Rust installer','ownership':'init-once; preserve identities and mutable runtime state'}})
c=pathlib.Path(a.cilium_bundle).read_bytes();assert hashlib.sha256(c).hexdigest()=='ffd004f6405d1d9b63b8e488d86d7eb44769f92d47c3c8df8069d8918a3ee155';(out/'cilium.bundle.json').write_bytes(c);components.append({'componentId':'cilium','requires':[],'bundleFile':'cilium.bundle.json','bundleSha256':'sha256:'+hashlib.sha256(c).hexdigest(),'source':{'publicBundleURL':'https://github.com/pillars-infra/network-gitops/releases/download/infra-component-v0.1.0-candidate.1/cilium.bundle.json','kind':'immutable upstream development tuple; not GA'}})
builtin('identity',['cilium'])
render('fabric-runtime','fabric','charts/re8ch-advanced-fabric',{'fabric':{'enabled':False},'advancedFabric':{'enabled':True,'instanceName':'pillars-fabric','runtimeNamespace':NS,'mode':'observe-only','applyEnabled':False,'nodes':[],'virtualIngress':{'enabled':False},'dns':{'enabled':False},'networkQuality':{'enabled':False},'nodeMeasurement':{'enabled':False},'serviceTrafficWindow':{'enabled':False}}},['identity'])
render('fabric-api','fabric','charts/fabric-api',{'image':img('fabric-api'),'auth':{'existingSecret':'fabric-api-auth'},'tls':{'existingSecret':'fabric-api-tls'},'target':{'instance':'pillars-fabric','observationService':'advanced-fabric-observation-api'}},['fabric-runtime'])
render('publicedge-runtime','publicedge','.',{'enabled':True,'nameservers':['pillars-authority-placeholder.invalid.'],'image':img('publicedge-runtime'),'records':{'managedEmpty':True},'discovery':{'enabled':False},'workload':{'hostNetwork':False,'nodeNames':['pillars-node-placeholder'],'maxUnavailable':1},'globalping':{'enabled':False}},['identity'])
render('publicedge-api','publicedge','charts/publicedge-api',{'image':img('publicedge-api'),'auth':{'existingSecret':'publicedge-api-auth'},'tls':{'existingSecret':'publicedge-api-tls'},'target':{'runtimeConfigMap':'public-edge-runtime'}},['publicedge-runtime'])
hub= {'image':img('among-runtime'),'adminTokenSecret':'among-hub-admin','replicaCount':1,'publication':{'enabled':False},'tls':{'existingSecret':'among-hub-tls'},'service':{'type':'NodePort','port':443,'nodePort':31645},'networkPolicy':{'enabled':False},'managedAccess':{'enabled':False}}
render('among-hub','among','charts/among-clusters-hub',hub,['identity'])
builtin('among-enrollment',['identity']);components[-1]['requiresByProfile']={'management':['among-hub']}
agent={'image':img('among-runtime'),'clusterID':'pillars-cluster-placeholder','tenant':'pillars-tenant-placeholder','trustDomain':'pillars-trust-placeholder.invalid','hubEndpoint':'https://among-clusters-hub.pillars-system.svc:443','hubTLS':{'caSecret':'among-hub-ca'},'identitySecret':'among-clusters-agent-identity','invitation':{'existingSecret':'among-clusters-invitation'},'syncInterval':'15s','gateway':{'enabled':True,'listener':{'enabled':False}},'networkPolicy':{'enabled':False},'managedAccess':{'enabled':False}}
render('among-agent','among','charts/among-clusters-agent',agent,['among-enrollment'])
# Split Gateway activation from Agent enrollment so its real local public bundle exists first.
old=next(c for c in components if c['componentId']=='among-agent');af=out/old['bundleFile'];all_agent=json.loads(af.read_text());gate_ids={r['resourceId'] for r in all_agent['resources'] if r['document']['metadata']['name'].startswith('among-clusters-gateway')}
gateway={k:all_agent[k] for k in ['schemaVersion','excludedHelmResources']};gateway.update({'componentId':'among-gateway','resources':[r for r in all_agent['resources'] if r['resourceId'] in gate_ids],'bindings':[b for b in all_agent['bindings'] if b['resourceId'] in gate_ids],'healthChecks':[c for c in all_agent['healthChecks'] if c['resourceId'] in gate_ids]})
for r in gateway['resources']:
 if r['document']['kind']=='Deployment':
  pod=r['document']['spec']['template']['spec'];pod.setdefault('volumes',[]).append({'name':'local-peer-trust','secret':{'secretName':'among-local-trust','items':[{'key':'ca.crt','path':'ca.crt'}]}})
  for container in pod['containers']:container.setdefault('volumeMounts',[]).append({'name':'local-peer-trust','mountPath':'/peer-bundles','readOnly':True})
# Peer CA is deliberately a Gateway-only dependency. The Agent creates identity before local trust exists.
all_agent['resources']=[r for r in all_agent['resources'] if r['resourceId'] not in gate_ids];all_agent['bindings']=[b for b in all_agent['bindings'] if b['resourceId'] not in gate_ids];all_agent['healthChecks']=[c for c in all_agent['healthChecks'] if c['resourceId'] not in gate_ids];data=(json.dumps(all_agent,indent=2)+'\n').encode();af.write_bytes(data);old['bundleSha256']='sha256:'+hashlib.sha256(data).hexdigest()
builtin('among-local-trust',['among-agent']);data=(json.dumps(gateway,indent=2)+'\n').encode();gf=out/'among-gateway.bundle.json';gf.write_bytes(data);components.append({'componentId':'among-gateway','requires':['among-local-trust'],'bundleFile':gf.name,'bundleSha256':'sha256:'+hashlib.sha256(data).hexdigest(),'source':old['source']})
render('among-api','among','charts/among-api',{'image':img('among-api'),'auth':{'existingSecret':'among-api-auth'},'tls':{'existingSecret':'among-api-tls'},'target':{'serviceNamespace':NS,'services':[],'peers':[],'policies':[],'allowEmpty':True}},['among-gateway'])
profiles=[{'profileId':'management','name':'Management: all product components','componentIds':['cilium','identity','fabric-runtime','fabric-api','publicedge-runtime','publicedge-api','among-hub','among-enrollment','among-agent','among-local-trust','among-gateway','among-api'],'settingsSchema':{'type':'object','additionalProperties':False,'properties':{'api.serviceType':{'type':'string','enum':['ClusterIP','NodePort'],'default':'ClusterIP','description':'Expose native product APIs on owner nodes; TLS and token remain mandatory'},'publicedge.nameserver':{'type':'string','default':'ns.pillars.invalid.','description':'Owner authority identity; invalid reserved domain is isolated lab only'},'among.trustDomain':{'type':'string','default':'customer.invalid','description':'Owner SPIFFE trust domain; no RE8CH account'},'among.advertisedHubURL':{'type':'string','description':'Owner-reachable HTTPS Hub address; private node default is local-test only'}},'required':[]}}, {'profileId':'edge','name':'Edge: foundation and enrolled Among transport','componentIds':['cilium','identity','among-enrollment','among-agent','among-local-trust','among-gateway','among-api'],'settingsSchema':{'type':'object','additionalProperties':False,'properties':{},'required':[]}}]
if a.public:
 for component in components:
  if 'bundleFile' in component:component['bundleUrl']=a.bundle_base_url.rstrip('/')+'/'+component.pop('bundleFile')
lock={'schemaVersion':1,'releaseId':'pillars-infra-full-candidate.1' if a.public else 'pillars-infra-full-local-candidate.1','localOnly':not a.public,'taskImage':a.task_image,'profiles':profiles,'components':components,'limitations':(['candidate release; consumer scope remains explicitly limited'] if a.public else ['local imported runtime/API images; not a public release'])+['Among networkPolicy false in isolated lab; no production isolation claim','observe-only Fabric; no route/BGP write claim','idle Among has no default business Peer/Policy/Service','Helm test hooks are replaced by explicit native verification, not ordinary SSA pretending Helm lifecycle','edge requires owner one-time enrollment bundle; no management CA private key is copied']};data=(json.dumps(lock,indent=2)+'\n').encode();(out/'release.lock.json').write_bytes(data);(out/'release.lock.sha256').write_text(hashlib.sha256(data).hexdigest()+'\n');print(json.dumps({'output':str(out),'components':len(components),'lockSha256':hashlib.sha256(data).hexdigest(),'localOnly':not a.public}))
