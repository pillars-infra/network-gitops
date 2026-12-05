# Real API contract checks

Python is QA only. Install the pinned requirements in a private virtualenv and
run `check_live.py --base http://127.0.0.1:17900 --report /private/path/report.json`
against the actual Rust engine. The test accepts only a loopback HTTP target.

The check validates the formal OpenAPI 3.1 specification, the anonymously served
schema, session and origin boundaries, capabilities, error responses and
idempotent plan removal. It never starts or resumes an apply job. Reports contain
case names, paths, statuses and schema names; they exclude session tokens and
credential bodies. Error output excludes response instances as well.

For a positive customer plan, also specify `--kubeconfig /private/path/config`,
`--pod-cidr`, `--service-cidr` and `--api-host`. The kubeconfig stays in memory;
the newly created plan is removed even if response-schema validation fails.
Use `--profile`, `--namespace` and an optional private `--settings-json` flat
string map only for a profile the real engine reports available. This check does
not treat a profile declaration or a successful plan as deployment acceptance.

Actual local Chrome validation of UI operations remains a separate required
check. These HTTP and schema checks do not replace it.
