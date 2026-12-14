"""Exercise the built native submission process without accessing a cluster."""
import concurrent.futures
import json
import pathlib
import subprocess
import sys
import tempfile
import time
import uuid

binary = pathlib.Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as temp:
    root = pathlib.Path(temp)
    config = root / 'customer.json'
    # Invalid recipe intentionally stops before any Kubernetes access.
    config.write_text(json.dumps({'profile': 'customer'}))
    state = root / 'state'
    request_id = str(uuid.uuid4())
    credential = 'FAKE_PRIVATE_CREDENTIAL_DO_NOT_PERSIST'
    command = [str(binary), 'install-start', '--config', str(config), '--state-dir', str(state),
               '--request-id', request_id, '--approve', '--expect-digest', 'a' * 64,
               '--credential-stdin', '--timeout', '1800']
    start = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        concurrent = list(pool.map(lambda _: subprocess.run(command, input=credential, text=True, capture_output=True), range(8)))
    assert all(r.returncode == 0 for r in concurrent), [r.stderr for r in concurrent]
    assert all(json.loads(r.stdout)["jobRef"] == request_id for r in concurrent)
    submitted = concurrent[0]
    assert time.monotonic() - start < 10
    response = json.loads(submitted.stdout)
    assert response['jobRef'] == request_id
    request = state / '.requests' / request_id
    deadline = time.monotonic() + 10
    while not (request / 'result.json').exists() and time.monotonic() < deadline:
        time.sleep(.02)
    assert json.loads((request / 'ack.json').read_text())['credentialRead']
    assert json.loads((request / 'result.json').read_text())['success'] is False
    # result.json is published before the failed child writes its final diagnostic.
    # Snapshot the log only after that write to measure replay effects alone.
    while b"native async execution stopped" not in (request / "worker.log").read_bytes() and time.monotonic() < deadline:
        time.sleep(.02)
    assert b"native async execution stopped" in (request / "worker.log").read_bytes()
    before = {str(p): p.stat().st_mtime_ns for p in request.iterdir()}
    for _ in range(3):
        replay = subprocess.run(command, input=credential, text=True, capture_output=True, check=True)
        assert json.loads(replay.stdout)['jobRef'] == request_id
    assert before == {str(p): p.stat().st_mtime_ns for p in request.iterdir()}
    changed = command.copy()
    changed[changed.index('--expect-digest') + 1] = 'b' * 64
    assert subprocess.run(changed, input=credential, text=True, capture_output=True).returncode != 0
    # Read-only status must work even while a different installer owns the claim.
    (state / '.writer-claim').mkdir()
    status = subprocess.run([str(binary), 'job-status', '--state-dir', str(state), '--job-ref', request_id],
                            text=True, capture_output=True, check=True)
    value = json.loads(status.stdout)
    assert value['status'] == 'interrupted' and value['recoveryRequired'] is True
    assert value['executionLiveness'] == 'not_inferred'
    assert (state / '.writer-claim').exists()
    for p in state.rglob('*'):
        if p.is_file():
            assert credential.encode() not in p.read_bytes(), p
    assert subprocess.run([str(binary), 'job-status', '--state-dir', str(state), '--job-ref', '../customer.json'],
                          text=True, capture_output=True).returncode != 0
print('native async process: submission, credential handoff, permanent replay binding, readonly status and privacy passed')
