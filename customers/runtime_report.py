#!/usr/bin/env python3
"""Reduce a real native installation record to a strict public declaration.

Raw record/UIDs never leave memory. Dedicated read identity, customer binding and
expected record UID are supplied by the opted-in operator, never inferred from
an Actions revision. A ready record without a native lifecycle receipt is not a
fresh reconcile result.
"""
import datetime as dt
import json
import re
import subprocess

API_VERSION = 'runtime.pillars-infra.github.io/v1'


def validate(value):
    if not isinstance(value, dict) or set(value) != {
            'apiVersion', 'customer', 'pillarsVersion', 'outcome', 'verification', 'observedHour'}:
        raise ValueError('runtime declaration fields differ from allowlist')
    if (value['apiVersion'] != API_VERSION
            or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', str(value['customer']))
            or not re.fullmatch(r'[0-9A-Za-z.+-]{1,40}', str(value['pillarsVersion']))
            or value['outcome'] != 'applied' or value['verification'] != 'not_inferred'):
        raise ValueError('invalid runtime declaration')
    observed = dt.datetime.strptime(value['observedHour'], '%Y-%m-%dT%H:00Z').replace(tzinfo=dt.timezone.utc)
    if observed > dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1):
        raise ValueError('runtime declaration is in the future')
    return value


def summarize(record, customer, expected_uid):
    if not expected_uid or record.get('metadata', {}).get('uid') != expected_uid:
        raise ValueError('customer installation record identity mismatch')
    data = json.loads(record.get('data', {}).get('installation.json', '{}'))
    annotations = record.get('metadata', {}).get('annotations', {})
    if (data.get('schemaVersion') != 1 or data.get('mode') != 'customer'
            or data.get('state') != 'ready' or data.get('fieldManager') != 'pillars-installer'
            or not data.get('targetUID')
            or annotations.get('infra.pillars.io/installation') != data['targetUID']
            or annotations.get('infra.pillars.io/managed-by') != 'pillars-installer'):
        raise ValueError('installation is not native customer-owned')
    receipt = data.get('runtimeReceipt')
    if not isinstance(receipt, dict):
        raise ValueError('no native lifecycle receipt; installed record alone is insufficient')
    # Reject extra receipt fields, rather than risk publishing accidental topology.
    if set(receipt) != {'apiVersion', 'pillarsVersion', 'outcome', 'verification', 'observedHour'}:
        raise ValueError('native receipt fields differ from allowlist')
    return validate(dict(receipt, customer=customer))


def collect(customer, expected_uid):
    result = subprocess.run(['kubectl', '--request-timeout=15s', 'get', 'configmap',
                             'pillars-network-installation', '-n', 'kube-system', '-o', 'json'],
                            capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError('installation record read failed')
    return summarize(json.loads(result.stdout), customer, expected_uid)
