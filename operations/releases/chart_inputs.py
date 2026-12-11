"""Provider-neutral pinned chart acquisition and rendering; no cluster access."""
import hashlib
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import urlsplit
import yaml

def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def fetch_chart(name,lock,cache,root,allowed_registry=None):
    chart=lock['chart']
    if set(chart) not in ({'path','sha256'},{'oci','sha256'}):
        raise ValueError('chart must declare one source and its archive digest')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]*',name) or not re.fullmatch(r'[0-9a-f]{64}',chart.get('sha256','')):
        raise ValueError('invalid chart name or archive digest')
    if 'path' in chart:
        path=(root/chart['path']).resolve()
        if root.resolve() not in path.parents or sha(path)!=chart['sha256']:raise ValueError('vendored chart digest mismatch')
        return path
    ref=chart['oci']
    parsed=urlsplit(ref)
    if parsed.scheme!='oci' or (not parsed.netloc or parsed.username is not None or parsed.password is not None or (allowed_registry and parsed.netloc!=allowed_registry)) or not re.fullmatch(r'/[a-z0-9/_.-]+@sha256:[0-9a-f]{64}',parsed.path) or parsed.query or parsed.fragment:
        raise ValueError('chart must bind an allowed OCI digest')
    path=cache/f"{name}-{chart['sha256']}.tgz"
    if path.exists():
        if sha(path)!=chart['sha256']:raise ValueError('cached chart digest mismatch')
        return path
    cache.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='network-chart-') as td:
        subprocess.run(['helm','pull',ref,'--destination',td],check=True,capture_output=True,timeout=120)
        charts=list(Path(td).glob('*.tgz'))
        if len(charts)!=1 or sha(charts[0])!=chart['sha256']:raise ValueError('downloaded chart digest mismatch')
        path.write_bytes(charts[0].read_bytes())
    return path

def checked_output(argv):
    result=subprocess.run(argv,capture_output=True,timeout=120)
    if result.returncode:raise ValueError('Helm render command failed; diagnostics withheld')
    return result.stdout

def render_output(release,chart,version,upgrade=True):
    spec=release['spec'];name=spec.get('releaseName',release['metadata']['name']);namespace=spec['targetNamespace']
    if release.get('sops') or spec.get('valuesFrom'):raise ValueError('restricted source requires protected resolution')
    with tempfile.TemporaryDirectory(prefix='network-helm-render-') as td:
        td=Path(td);values=td/'values.yaml';values.write_text(yaml.safe_dump(spec.get('values',{})));values.chmod(0o600)
        output=checked_output(['helm','template',name,str(chart),'--namespace',namespace,'--include-crds',*(['--is-upgrade'] if upgrade else []),'--kube-version',version,'--values',str(values)])
        rendered=td/'rendered.yaml';rendered.write_bytes(output);rendered.chmod(0o600)
        for post in spec.get('postRenderers',[]):
            if set(post)!={'kustomize'} or set(post['kustomize'])-{'patches','images'}:raise ValueError('unsupported Helm post renderer')
            k={'apiVersion':'kustomize.config.k8s.io/v1beta1','kind':'Kustomization','resources':['rendered.yaml'],**post['kustomize']}
            (td/'kustomization.yaml').write_text(yaml.safe_dump(k,sort_keys=False))
            output=checked_output(['kubectl','kustomize',str(td)])
            rendered.write_bytes(output)
        return output

