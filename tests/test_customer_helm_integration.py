"""Native lifecycle acceptance on an explicitly selected disposable kind cluster."""
import hashlib,json,os,shutil,subprocess,sys
from pathlib import Path
import pytest,yaml
ROOT=Path(__file__).resolve().parents[1]
CONFIG=os.environ.get('NETWORK_CUSTOMER_TEST_KUBECONFIG')
CONTEXT=os.environ.get('NETWORK_CUSTOMER_TEST_CONTEXT','')
pytestmark=pytest.mark.skipif(not CONFIG or not CONTEXT.startswith('kind-'),reason='explicit disposable kind connection required')

def test_native_helm_install_hook_replay_update_and_stale_plan(tmp_path):
 def run(args,ok=True):
  p=subprocess.run(args,text=True,capture_output=True,timeout=600)
  assert (p.returncode==0)==ok,p.stderr
  return p.stdout
 kube=['kubectl','--kubeconfig',CONFIG,'--context',CONTEXT]
 cli=[sys.executable,str(ROOT/'operations/releases/customer_install.py')]
 connection=['--driver','helm','--kubeconfig',CONFIG,'--context',CONTEXT]
 source=tmp_path/'chart';shutil.copytree(ROOT/'tests/fixtures/customer-chart',source)
 (source/'templates/hook.yaml').write_text('''apiVersion: batch/v1
kind: Job
metadata:
  name: {{ .Release.Name }}-hook
  annotations: {helm.sh/hook: post-install, helm.sh/hook-delete-policy: before-hook-creation}
spec:
  template:
    spec:
      restartPolicy: Never
      containers:
        - name: check
          image: docker.io/library/busybox:1.37.0@sha256:9db7b59979c38555a39def84a31fb98b5296952f9e3afd4f6f11f05b07adfab0
          command: [sh, -c, 'exit 0']
''')
 run(['helm','package',str(source),'--destination',str(tmp_path)])
 chart=next(tmp_path.glob('*.tgz'));config=tmp_path/'config.yaml';plan=tmp_path/'plan.json';receipt=tmp_path/'receipt.json'
 spec={'version':1,'installation':'customer-native','namespace':'customer-native','chart':{'path':chart.name,'sha256':hashlib.sha256(chart.read_bytes()).hexdigest()},'values':{'response':'first','bootstrap':False}}
 def prepare():
  config.write_text(yaml.safe_dump(spec));return json.loads(run(cli+['prepare',*connection,'--config',str(config),'--plan',str(plan)]))['planDigest']
 def apply(digest,ok=True):return run(cli+['apply',*connection,'--plan',str(plan),'--receipt',str(receipt),'--digest',digest,'--bootstrap'],ok)
 def probe():return run(kube+['get','--raw=/api/v1/namespaces/customer-native/services/customer-native-http:8080/proxy/health'])
 def hook_uid():return json.loads(run(kube+['get','job','customer-native-hook','-n','customer-native','-o','json']))['metadata']['uid']
 try:
  d=prepare();apply(d);assert probe()=='first';uid=hook_uid();original=plan.read_bytes()
  apply(d);assert hook_uid()==uid and json.loads(receipt.read_text())['releaseRevision']==1
  spec['values']['response']='second';d=prepare();apply(d);assert probe()=='second'
  plan.write_bytes(original);apply('sha256:'+hashlib.sha256(original).hexdigest(),False);assert probe()=='second'
 finally:
  run(['helm','uninstall','customer-native','-n','customer-native','--kubeconfig',CONFIG,'--kube-context',CONTEXT],ok=True)
  run(kube+['delete','namespace','customer-native'])
