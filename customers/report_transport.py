#!/usr/bin/env python3
"""Create a private kubeconfig for an opted-in customer's own API transport.

The reporting identity never reuses delivery credentials or requires a RE8CH
backend. Endpoint and CA are operator-owned environment configuration.
"""
import base64
import json
import os
from pathlib import Path
from urllib.parse import urlparse


def configure():
    endpoint = os.environ['CUSTOMER_KUBE_API_SERVER']
    parsed = urlparse(endpoint)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('report API transport requires an HTTPS endpoint')
    token = os.environ['EXECUTOR_TOKEN']
    ca = os.environ['KUBE_API_CA_PEM']
    if not token or not ca.strip():
        raise ValueError('report API identity/CA absent')
    cluster = {'server': endpoint, 'certificate-authority-data': base64.b64encode(ca.encode()).decode()}
    if os.environ.get('CUSTOMER_KUBE_API_TLS_NAME'):
        cluster['tls-server-name'] = os.environ['CUSTOMER_KUBE_API_TLS_NAME']
    value = {'apiVersion': 'v1', 'kind': 'Config',
             'clusters': [{'name': 'customer', 'cluster': cluster}],
             'users': [{'name': 'reporter', 'user': {'token': token}}],
             'contexts': [{'name': 'reporter', 'context': {'cluster': 'customer', 'user': 'reporter'}}],
             'current-context': 'reporter'}
    path = Path(os.environ['KUBECONFIG'])
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w') as handle:
        json.dump(value, handle)


if __name__ == '__main__':
    configure()
