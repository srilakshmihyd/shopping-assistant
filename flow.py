"""Draws the running system: machines, pods, and where the requests went.

In Cloud Shell:  python3 flow.py          (the last 10 minutes)
                 python3 flow.py 30       (the last 30 minutes)
It only looks. It changes nothing.
"""

import json
import re
import subprocess
import sys

MINUTES = int(sys.argv[1]) if len(sys.argv) > 1 else 10


def kubectl(*words):
    done = subprocess.run(["kubectl", *words], capture_output=True, text=True)
    return done.stdout if done.returncode == 0 else ""


def cores(text):  # "250m" -> 0.25
    return float(text[:-1]) / 1000 if text.endswith("m") else float(text or 0)


def gigabytes(text):  # "32880372Ki" -> 31
    return int(text.removesuffix("Ki")) / 1024 / 1024


nodes = json.loads(kubectl("get", "nodes", "-o", "json") or '{"items": []}')["items"]
pods = json.loads(kubectl("get", "pods", "-o", "json") or '{"items": []}')["items"]
pods = [p for p in pods if p["status"]["phase"] in ("Running", "Pending")]
busy = {line.split()[0]: line.split()[1:] for line in kubectl("top", "pods", "--no-headers").splitlines()}
if not nodes:
    sys.exit("I see no machines. Is kubectl connected to the cluster, and are the pods switched on?")

# 1. Machines, and the pods on each
total = sum(cores(n["status"]["capacity"]["cpu"]) for n in nodes)
print(f"\nMACHINES: {len(nodes)}, with {total:.0f} CPUs in total.  YOUR PODS: {len(pods)}\n")
for node in nodes:
    labels, size = node["metadata"]["labels"], node["status"]["capacity"]
    print(f"[{node['metadata']['name'][-14:]}]  {labels.get('node.kubernetes.io/instance-type')},"
          f" zone {labels.get('topology.kubernetes.io/zone')}, {size['cpu']} CPUs, {gigabytes(size['memory']):.0f} GB")
    here = [p for p in pods if p["spec"].get("nodeName") == node["metadata"]["name"]]
    for pod in here:
        name = pod["metadata"]["name"]
        asked = pod["spec"]["containers"][0]["resources"].get("requests", {}).get("cpu", "?")
        cpu, memory = busy.get(name, ["?", "?"])
        print(f"    {name:36} uses {cpu:>5} of {asked} CPU, {memory} memory")
    if not here:
        print("    (only Google's helper pods)")
for pod in pods:
    if not pod["spec"].get("nodeName"):
        print(f"[waiting for a machine]  {pod['metadata']['name']}")


# 2. Requests: every pod writes one line for each request it answered
def count(app):
    counts = {}
    for pod in pods:
        if pod["metadata"]["labels"].get("app") != app:
            continue
        lines = kubectl("logs", pod["metadata"]["name"], f"--since={MINUTES}m").splitlines()
        requests = [line for line in lines if re.search(r'"(GET|POST|PUT|DELETE) /', line)]
        requests = [line for line in requests if "/api/health" not in line and "GoogleHC" not in line]
        asking = [line for line in requests if "/api/state" in line]
        counts[pod["metadata"]["name"]] = (len(requests) - len(asking), len(asking))
    return counts


def draw(title, app, asking_too):
    counts = count(app)
    everything = sum(clicks for clicks, _ in counts.values())
    print(f"   {title}")
    for name, (clicks, asking) in counts.items():
        share = clicks / everything if everything else 0
        extra = f'   (+ {asking} "anything new?" and health checks)' if asking_too else ""
        print(f"        {name:36} {clicks:5} requests {share:5.0%} {'█' * round(share * 20)}{extra}")


print(f"\nREQUESTS in the last {MINUTES} minutes\n")
print("Visitors → LOAD BALANCER")
draw("├─ /api  → backend", "backend", True)
draw("└─ /     → website (the CDN answers many of these itself)", "website", False)
if any(p["metadata"]["labels"].get("app") == "backend-test" for p in pods):
    print("\nLoad test (k6) → directly, without the load balancer")
    draw("└─ backend-test", "backend-test", True)
print()
