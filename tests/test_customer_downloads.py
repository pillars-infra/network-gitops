"""The existing hosted validation job exercises clean customer downloads."""
from pathlib import Path
import os
import subprocess
import sys

import pytest


@pytest.mark.skipif(os.getenv('RUNNER_ENVIRONMENT') != 'github-hosted'
                    or os.getenv('GITHUB_WORKFLOW') != 'validate'
                    or os.getenv('GITHUB_JOB') != 'render',
                    reason='requires a disposable hosted validation runner')
@pytest.mark.parametrize('repo', ['public-edge-manager', 'among-clusters', 'advanced-fabrics-core',
                                  'mihomos-cluster', 'network-gitops'])
def test_public_customer_install(repo):
    check = Path(__file__).resolve().parents[1] / 'operations/customer-check/verify.py'
    subprocess.run([sys.executable, str(check), repo], check=True, timeout=420)
