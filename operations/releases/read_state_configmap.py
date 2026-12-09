"""Read one release state through the same bounded transport as selection."""
import argparse
from pathlib import Path
import subprocess
import time

from operation_materialize import state_configmap_name
from select_accepted_releases import read_state
from ssa_compare import safe_failure_reason


def read(namespace, release_id, output, runner=subprocess.run, sleeper=time.sleep):
    result = read_state(['kubectl', 'get', 'configmap', state_configmap_name(release_id),
                         '--namespace', namespace, '--ignore-not-found', '-o', 'json'],
                        runner, sleeper)
    if result.returncode:
        raise RuntimeError(safe_failure_reason(RuntimeError(result.stderr or result.stdout)))
    output.write_text(result.stdout)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--namespace', required=True)
    parser.add_argument('--release-id', required=True)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    read(args.namespace, args.release_id, args.output)
