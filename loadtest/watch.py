"""Shows, every 10 seconds, which pods and machines are doing the work.

    ./loadtest/run.sh watch            the load test
    ./loadtest/run.sh watch backend    your live site
"""

import json
import subprocess
import sys
import time

APP = sys.argv[1] if len(sys.argv) > 1 else "backend-test"
SECONDS = 10


def kubectl(*words):
    done = subprocess.run(["kubectl", *words], capture_output=True, text=True)
    return done.stdout if done.returncode == 0 else ""


total = {}
while True:
    started = time.time()
    pods = json.loads(kubectl("get", "pods", "-l", f"app={APP}", "-o", "json") or '{"items": []}')["items"]
    cpu = {line.split()[0]: line.split()[1] for line in kubectl("top", "pods", "--no-headers").splitlines()}
    rows = []
    for pod in pods:
        name = pod["metadata"]["name"]
        # A pod writes one line for each request it answers.
        lines = kubectl("logs", name, f"--since={SECONDS}s").splitlines()
        requests = sum(' /api/' in line and "/api/health" not in line for line in lines)
        total[name] = total.get(name, 0) + requests
        rows.append((pod["spec"].get("nodeName", "waiting")[-4:], name[-5:], pod["status"]["phase"], cpu.get(name, "?"), requests, total[name]))
    now, everything = sum(row[4] for row in rows), sum(row[5] for row in rows)
    print(f"\n{time.strftime('%H:%M:%S')}  LOAD BALANCER → {APP}: {now / SECONDS:.1f} requests a second")
    print("  machine  pod    status     CPU    last 10 s   since start")
    for machine, pod, status, used, requests, so_far in sorted(rows):
        share = so_far / everything if everything else 0
        print(f"  {machine:7}  {pod}  {status:8} {used:>5}  {requests:8}   {so_far:8}  {share:4.0%} {'█' * round(share * 20)}")
    if not rows:
        print("  No pods found. Run first: ./loadtest/run.sh start")
    sys.stdout.flush()
    time.sleep(max(0, SECONDS - (time.time() - started)))
