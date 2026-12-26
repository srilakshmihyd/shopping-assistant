"""Shows, every 10 seconds, which pods and machines are doing the work.

    ./loadtest/run.sh watch
"""

import json
import subprocess
import sys
import time

APP = sys.argv[1] if len(sys.argv) > 1 else "backend"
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
        lines = [line for line in lines if " /api/" in line and "/api/health" not in line]
        kinds = [sum(part in line for line in lines) for part in ("/api/search", "/api/cart", "/pay ")]
        total[name] = total.get(name, 0) + len(lines)
        rows.append((pod["spec"].get("nodeName", "waiting")[-4:], name[-5:], cpu.get(name, "?"), len(lines), *kinds, total[name]))
    now, everything = sum(row[3] for row in rows), sum(row[7] for row in rows)
    print(f"\n{time.strftime('%H:%M:%S')}  LOAD BALANCER → {APP}: {now / SECONDS:.1f} requests a second")
    print("                          --- last 10 seconds ---")
    print("  machine  pod      CPU    all  search  cart  pay    since start")
    for machine, pod, used, requests, search, cart, pay, so_far in sorted(rows):
        share = so_far / everything if everything else 0
        print(f"  {machine:7}  {pod}  {used:>5}  {requests:5}  {search:6}  {cart:4}  {pay:3}   {so_far:12}  {share:4.0%} {'█' * round(share * 20)}")
    if not rows:
        print("  No pods found. Are they switched on?")
    sys.stdout.flush()
    time.sleep(max(0, SECONDS - (time.time() - started)))
