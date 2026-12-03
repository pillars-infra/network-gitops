import os
from pathlib import Path
import re
import subprocess
import sys
import textwrap

ROOT = Path(__file__).parents[1]
WORKFLOW = (ROOT / '.github/workflows/static-release.yml').read_text()
TARGET = 'gateway.networking.k8s.io/HTTPRoute/toolhive-system/tools-service-tenant-mcp'
CONTRACT = ROOT / 'contracts/networking-native-toolhive-system.yaml'


def test_dry_run_and_execution_materialize_only_the_selected_object():
    scripts = re.findall(r'          import os,sys,yaml\n.*?          PY', WORKFLOW, re.S)
    assert len(scripts) == 2
    for script in scripts:
        code = textwrap.dedent(script.removesuffix('          PY'))
        env = dict(os.environ, REVIEWED_FORCE_OBJECT=TARGET)
        result = subprocess.run([sys.executable, '-', str(CONTRACT)], input=code, text=True, env=env, capture_output=True)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [TARGET]
        result = subprocess.run([sys.executable, '-', str(CONTRACT)], input=code, text=True, env=dict(env, REVIEWED_FORCE_OBJECT='core/Secret/toolhive-system/unreviewed'), capture_output=True)
        assert result.returncode != 0


def test_unreviewed_or_non_force_selection_fails_before_execution():
    code = textwrap.dedent(re.search(r"          import os,yaml\n.*?(?=          PYVALIDATE)", WORKFLOW, re.S).group())
    for target, force, success in [(TARGET, 'true', True), (TARGET, 'false', False), ('core/Secret/toolhive-system/unreviewed', 'true', False)]:
        result = subprocess.run([sys.executable, '-'], input=code, text=True, env=dict(os.environ, CONTRACT=str(CONTRACT), REVIEWED_FORCE_OBJECT=target, FORCE_TAKEOVER=force), capture_output=True)
        assert (result.returncode == 0) is success, result.stderr
