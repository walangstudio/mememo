"""Spawn the hook the way an agent does and report p50/p95. Works on a temporary copy of the memory files."""

import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "mememo", "hook.py")
PROMPTS = [
    "the cmd window keeps flashing when hooks run",
    "can I merge this PR now?",
    "portable-pty ConPTY hangs on windows",
    "write a haiku about autumn leaves",
    "how do I land three dependent PRs without the top ones closing",
]


def main(n=30):
    live = os.environ.get("MEMEMO_HOME") or os.path.expanduser("~/.mememo")
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(os.path.join(live, "memory"), os.path.join(tmp, "memory"))
        env = {**os.environ, "MEMEMO_HOME": tmp}
        subprocess.run([sys.executable, "-I", "-S", HOOK, "sweep"], env=env, check=True)
        measure(n, env)


def measure(n, env):
    py = sys.executable
    pyw = os.path.join(os.path.dirname(py), "pythonw.exe")
    py = pyw if os.path.exists(pyw) else py
    for event in ("UserPromptSubmit", "SessionStart"):
        lat, size = [], 0
        for i in range(n + 2):
            payload = {
                "hook_event_name": event,
                "prompt": PROMPTS[i % len(PROMPTS)],
                "cwd": os.getcwd(),
                "session_id": f"bench-{time.time_ns()}",
                "source": "startup",
            }
            t = time.perf_counter()
            r = subprocess.run(
                [py, "-I", "-S", HOOK],
                input=json.dumps(payload).encode(),
                capture_output=True,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if i >= 2:
                lat.append((time.perf_counter() - t) * 1000)
                size = max(size, len(r.stdout))
            if r.stdout:
                json.loads(r.stdout)
        lat.sort()
        print(
            f"{event:17} p50 {statistics.median(lat):6.1f}ms  p95 {lat[int(.95 * len(lat)) - 1]:6.1f}ms"
            f"  p99 {lat[int(.99 * len(lat)) - 1]:6.1f}ms  max {lat[-1]:6.1f}ms  over 200ms {sum(x > 200 for x in lat)}"
            f"  max-output {size}B"
        )


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 30)
