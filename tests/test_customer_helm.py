import base64
import hashlib
import json
from pathlib import Path
import sys
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'operations/releases'))
import customer_helm as h

class Target:
    prefix=['kubectl','--kubeconfig','connection','--context','customer']
    def __init__(self):self.calls=[]
    def identity(self):return 'customer-cluster'
    def run(self,args):self.calls.append(args);return 'v4.2.3'
    def call(self,*args):
        self.calls.append(args)
        if args[0]=='get':return json.dumps({'status':{'desiredNumberScheduled':1,'numberReady':1}})
        return ''

def plan():
    archive=b'bound-chart'
    return {'version':1,'driver':'helm','clusterUID':'customer-cluster','helmVersion':'v4.2.3',
            'chartArchive':base64.b64encode(archive).decode(),'chartSHA256':hashlib.sha256(archive).hexdigest(),
            'bootstrapRequired':True,'installation':'customer','namespace':'default','values':{},'expectedRelease':None,
            'inventory':[{'kind':'DaemonSet','name':'customer','namespace':'default','hook':''}]}

@pytest.mark.parametrize('change,match',[
    (lambda p:p.update(clusterUID='other'),'another cluster'),
    (lambda p:p.update(helmVersion='other'),'Helm version'),
    (lambda p:p.update(chartSHA256='0'*64),'archive'),
])
def test_rejects_changed_review_boundaries(tmp_path,change,match):
    p=plan();change(p)
    with pytest.raises(h.HelmRejected,match=match):h.apply(p,'sha256:accepted',Target(),tmp_path,True)

def test_bootstrap_and_revision_fences(tmp_path,monkeypatch):
    with pytest.raises(h.HelmRejected,match='bootstrap'):h.apply(plan(),'accepted',Target(),tmp_path)
    monkeypatch.setattr(h,'release',lambda *a:{'revision':2,'status':'deployed','description':'external'})
    with pytest.raises(h.HelmRejected,match='changed after'):h.apply(plan(),'accepted',Target(),tmp_path,True)

def test_replay_observes_workloads_without_running_hooks(tmp_path,monkeypatch):
    monkeypatch.setattr(h,'release',lambda *a:{'revision':2,'status':'deployed','description':'network-customer:accepted'})
    t=Target();receipt=h.apply(plan(),'accepted',t,tmp_path,True)
    assert receipt['delivery']=='accepted-replay' and receipt['functionalVerification']=='unverified'
    assert receipt['workloadsObserved']==1
    assert not any('upgrade' in c or 'install' in c for c in t.calls)

def test_helm_zero_placement_is_not_success(tmp_path,monkeypatch):
    monkeypatch.setattr(h,'release',lambda *a:{'revision':2,'status':'deployed','description':'network-customer:accepted'})
    t=Target();t.call=lambda *a:json.dumps({'status':{'desiredNumberScheduled':0}})
    with pytest.raises(h.HelmRejected,match='ready placement'):h.apply(plan(),'accepted',t,tmp_path,True)
