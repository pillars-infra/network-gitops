"""Validate real loopback engine responses; never apply a job or persist credentials."""
import argparse
import json
from pathlib import Path
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit

from jsonschema import Draft202012Validator
from openapi_spec_validator import validate_spec


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--base', required=True)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--kubeconfig', type=Path)
    parser.add_argument('--pod-cidr')
    parser.add_argument('--service-cidr')
    parser.add_argument('--api-host')
    parser.add_argument('--profile', default='foundation')
    parser.add_argument('--namespace', default='pillars-system')
    parser.add_argument('--settings-json', type=Path)
    options = parser.parse_args()
    base = options.base.rstrip('/')
    parsed = urlsplit(base)
    if parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost', '::1') or parsed.path:
        parser.error('Only an explicit local HTTP engine base is permitted')
    spec = json.loads((Path(__file__).parents[2] / 'openapi.json').read_text())
    validate_spec(spec)
    cases = []

    def validate_response(name, schema, data):
        errors = list(Draft202012Validator({'$ref': '#/components/schemas/' + schema,
                                           'components': spec['components']}).iter_errors(data))
        if errors:
            # A validator's default exception includes the instance, which might
            # contain a session token. Report only the failing schema path.
            raise AssertionError(f'{name}: response schema mismatch at {list(errors[0].absolute_schema_path)}')

    def call(name, path, method='GET', body=None, headers=None, status=200, schema=None):
        request_headers = dict(headers or {})
        if body is not None:
            request_headers['Content-Type'] = 'application/json'
        request = urllib.request.Request(base + path, method=method, headers=request_headers,
                                         data=None if body is None else json.dumps(body).encode())
        try:
            response = urllib.request.urlopen(request, timeout=90)
        except urllib.error.HTTPError as error:
            response = error
        assert response.status == status, f'{name}: expected {status}, received {response.status}'
        data = json.loads(response.read())
        if schema:
            validate_response(name, schema, data)
        cases.append({'case': name, 'method': method, 'path': path, 'status': response.status,
                      'validatedSchema': schema})
        return data

    published = call('anonymous-openapi', '/openapi.json')
    assert published == spec, 'Published contract differs from source'
    call('cross-origin-openapi', '/openapi.json', headers={'Origin':'http://untrusted.invalid'}, status=403, schema='Error')
    assert call('health', '/healthz') == {'status':'ok'}
    call('missing-session', '/v1/capabilities', status=401, schema='Error')
    call('missing-session-plan', '/v1/plans', method='POST', body={}, status=401, schema='Error')
    call('missing-session-job', '/v1/jobs/qa-missing-job', status=401, schema='Error')
    call('cross-origin-bootstrap', '/v1/session', method='POST', body={},
         headers={'Origin': 'http://untrusted.invalid', 'X-Pillars-Client': 'local-ui'},
         status=403, schema='Error')
    session = call('session', '/v1/session', method='POST', body={},
                   headers={'Origin': base, 'X-Pillars-Client': 'local-ui'}, schema='Session')
    authorization = {'X-Pillars-Session': session['sessionToken']}
    call('capabilities', '/v1/capabilities', headers=authorization, schema='Capabilities')
    for case, extra, expected_field in [
        ('reject-invalid-namespace-before-identity', {'namespace':'Bad/Namespace'}, 'namespace'),
        ('reject-unknown-foundation-setting-before-identity', {'settings':{'qa.unknown':'must-not-be-ignored'}}, 'settings'),
    ]:
        result = call(case, '/v1/plans', method='POST',
                      body={'kubeconfig':'{}', 'inputs':{}, 'profile':'foundation',
                            'namespace':'pillars-system', 'settings':{}, **extra},
                      headers=authorization, status=400, schema='Error')
        assert expected_field in result['error'].lower(), f'{case}: validation did not reject the declared field before identity handling'
    call('valid-token-wrong-origin', '/v1/capabilities',
         headers={**authorization, 'Origin': 'http://untrusted.invalid'}, status=403, schema='Error')
    call('rebound-host', '/healthz', headers={'Host': 'untrusted.invalid'}, status=403, schema='Error')
    invalid_inputs = {'network.podCIDR': '10.82.0.0/16', 'network.serviceCIDR': '10.83.0.0/16',
                      'network.apiServerHost': '127.0.0.1', 'network.apiServerPort': '6443',
                      'network.kubeProxyReplacement': 'false'}
    call('invalid-kubeconfig', '/v1/plans', method='POST', body={'kubeconfig': '{}', 'inputs': invalid_inputs},
         headers=authorization, status=400, schema='Error')
    call('unknown-plan-start', '/v1/jobs', method='POST', body={'planID': 'qa-missing-plan', 'digest': '0' * 64},
         headers=authorization, status=400, schema='Error')
    for suffix in ('', '/resume', '/verify'):
        call('unknown-job' + suffix, '/v1/jobs/qa-missing-job' + suffix,
             method='POST' if suffix else 'GET', headers=authorization, status=400, schema='Error')
    call('delete-absent-plan', '/v1/plans/qa-missing-plan', method='DELETE', headers=authorization,
         schema='ForgetPlan')

    if options.kubeconfig:
        if not all((options.pod_cidr, options.service_cidr, options.api_host)):
            parser.error('Positive plan requires explicit --pod-cidr --service-cidr --api-host')
        inputs = {**invalid_inputs, 'network.podCIDR': options.pod_cidr,
                  'network.serviceCIDR': options.service_cidr, 'network.apiServerHost': options.api_host}
        settings = json.loads(options.settings_json.read_text()) if options.settings_json else {}
        if not isinstance(settings, dict) or not all(isinstance(key,str) and isinstance(value,str) for key,value in settings.items()):
            parser.error('Settings must be a flat JSON map of strings')
        plan = call('positive-plan', '/v1/plans', method='POST',
                    body={'kubeconfig': options.kubeconfig.read_text(), 'inputs': inputs,
                          'profile': options.profile, 'namespace': options.namespace, 'settings': settings},
                    headers=authorization)
        try:
            validate_response('positive-plan', 'Plan', plan)
            cases[-1]['validatedSchema'] = 'Plan'
        finally:
            call('release-positive-plan', '/v1/plans/' + quote(plan['planID'], safe=''), method='DELETE',
                 headers=authorization, schema='ForgetPlan')

    report = {'openapiVersion': spec['openapi'], 'specificationValid': True, 'cases': cases,
              'appliedAnyJob': False, 'persistedCredentialsOrTokens': False}
    if options.report:
        options.report.write_text(json.dumps(report, indent=2) + '\n')
        options.report.chmod(0o600)
    print(json.dumps({'validatedCases': len(cases), 'specificationValid': True, 'appliedAnyJob': False}))


if __name__ == '__main__':
    main()
