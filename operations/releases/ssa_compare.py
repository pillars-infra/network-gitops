"""Bounded retries for read-only SSA projections and transient transports."""
import time
from kube_transport import transient_failure
def retry_read_conflict(read_and_project, sleeper=time.sleep):
    for attempt in range(3):
        try:
            return read_and_project()
        except RuntimeError as error:
            # This callback only GETs and server-dry-runs. Never retry actual
            # writes, ownership conflicts, admission denials or auth failures.
            retryable = ('the object has been modified' in str(error)
                         or transient_failure('', str(error)))
            if attempt == 2 or not retryable:
                raise
            if transient_failure('', str(error)):
                sleeper(2 ** attempt)


def safe_failure_reason(error):
    message = str(error).lower()
    if 'the object has been modified' in message or 'category=resource-version-conflict;' in message:
        return 'concurrent object update after bounded read-only retries'
    if ('conflict with' in message or 'conflicts with' in message
            or 'field manager conflict' in message or 'category=field-ownership-conflict;' in message):
        return 'SSA field ownership conflict'
    if 'forbidden' in message or 'unauthorized' in message:
        return 'authorization denied'
    from kube_transport import transient_failure
    if (transient_failure('', message) or 'category=transient;' in message
            or 'timeout' in message or 'timed out' in message
            or 'deadline exceeded' in message or 'serviceunavailable' in message):
        return 'API transport or availability failure'
    return 'API request rejected; raw diagnostics withheld'
