"""Local-only reuse for the deterministic handoff fixture suite. No live evidence."""
import hashlib
import json
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time

root = Path(__file__).resolve().parent
cache = root.parent / "target" / "handoff-checks"
cache.mkdir(parents=True, exist_ok=True)
inputs = [root / f for f in ("handoff.py", "test_handoff.py", "check_handoff.py")]
inputs.append(Path(sys.executable))
inputs.extend(sorted(Path(__import__("unittest").__file__).parent.glob("*.py")))
context = dict(platform=platform.platform(), python=sys.version,
               inputs={str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs})
key = hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()
record = cache / (key + ".json")
if record.exists():
    result = json.loads(record.read_text())
    if result["context"] == context and result["exit"] == 0:
        print("Reused local fixture result", key, result["time"], result["output"])
        sys.exit(0)
run = subprocess.run([sys.executable, "-I", "-B", "-m", "unittest", "discover",
                      "-s", str(root), "-p", "test_handoff.py", "-v"],
                     capture_output=True, text=True)
output = run.stdout + run.stderr
print(key, output)
if run.returncode or "Ran 0 tests" in output:
    sys.exit(1)
with tempfile.NamedTemporaryFile(dir=cache, mode="w", delete=False) as tmp:
    json.dump(dict(context=context, exit=0, time=time.time(), output=output), tmp)
Path(tmp.name).replace(record)
