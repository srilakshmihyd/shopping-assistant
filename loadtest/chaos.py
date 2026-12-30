"""Breaks the site on purpose while customers are shopping, and writes a report.

    ./loadtest/run.sh chaos              all scenarios
    ./loadtest/run.sh chaos stripe       only those with "stripe" in their name

Only in test mode. Whatever happens, everything is repaired at the end.
"""

import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SITE = f"http://{os.environ['ENTRANCE']}"
SPEED = float(os.environ.get("SPEED", 1))  # only for trying out this script
REPORT = Path(__file__).parent / "chaos-report.md"
PARTS = ["backend", "website", "worker", "pretend-store", "redis", "agent", "tools", "receipts"]
SHOP = f"app in ({', '.join(PARTS)})"


# ---------- Tools ----------


def wait(seconds):
    time.sleep(seconds / SPEED)


def kubectl(*words, must_work=True):
    done = subprocess.run(["kubectl", *words], capture_output=True, text=True, timeout=400)
    if done.returncode and must_work:
        raise RuntimeError(f"kubectl {' '.join(words)[:80]}: {done.stderr.strip()[-200:]}")
    return done.stdout


def python_in(deployment, code):
    """Runs a few lines of Python inside one of our pods. Its last line prints JSON."""
    for _ in range(5):  # the pod may be the one that we have just deleted
        try:
            return json.loads(kubectl("exec", f"deployment/{deployment}", "--", "python", "-c", code).splitlines()[-1])
        except (RuntimeError, ValueError, IndexError) as problem:
            error = problem
            wait(5)
    raise RuntimeError(error)


def outside(path, method="GET"):
    return python_in("outside", f"import urllib.request as u; print(u.urlopen(u.Request('http://localhost:8002{path}', method='{method}')).read().decode())")


def ask(path, user=1901, method="GET", data=None, timeout=10):
    """One click. Gives (status, answer). Status 0 means: no answer."""
    headers = {"Cookie": f"session=load-{user}", "Content-Type": "application/json"}
    body = json.dumps(data).encode() if data is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request(SITE + path, body, headers, method=method), timeout=timeout) as answer:
            text = answer.read()
            return answer.status, json.loads(text) if path.startswith("/api/") else text
    except urllib.error.HTTPError as error:
        return error.code, None
    except (OSError, ValueError):
        return 0, None


# ---------- Is everything there again? ----------

closed_machines = set()
right_image = None  # the backend version that was live when we started


def missing_parts():
    """The parts that do not have all their pods, or still have pods of an older version."""
    found = {d["metadata"]["name"]: d for d in json.loads(kubectl("get", "deployments", "-o", "json"))["items"]}
    missing = []
    for part in PARTS:
        wanted = found[part]["spec"].get("replicas", 1)
        status = found[part].get("status", {})
        counts = [status.get(name, 0) for name in ("replicas", "updatedReplicas", "readyReplicas")]
        if wanted < 1 or counts != [wanted] * 3:
            missing.append(part)
    return missing


def switch_everything_on():
    """Undoes everything that any scenario can do. Doing it twice does no harm."""
    for part in ("redis", "pretend-store"):
        kubectl("scale", "deployment", part, "--replicas=1", must_work=False)
    kubectl("annotate", "scaledobject", "worker", "autoscaling.keda.sh/paused-replicas-", must_work=False)
    guard(1, must_work=False)
    for machine in list(closed_machines):
        kubectl("uncordon", machine, must_work=False)
        closed_machines.discard(machine)
    if right_image:
        kubectl("set", "image", "deployment/backend", f"backend={right_image}", must_work=False)
    try:
        outside("/control", "POST")
    except RuntimeError as error:
        print(f"The stand-ins do not answer: {error}")


def wait_until_complete():
    """No scenario may start before every pod is back. Gives the seconds it took, or None."""
    started = time.time()
    helped = False
    while time.time() - started < 420:
        missing = missing_parts()
        if not missing and ask("/api/state")[0] == 200:
            return time.time() - started
        if not helped and time.time() - started > 180 / SPEED:
            print(f"            still missing: {', '.join(missing) or 'the site does not answer'}. Switching everything on again.", flush=True)
            switch_everything_on()
            helped = True
        time.sleep(3)
    return None


# ---------- One more customer, who comes every second ----------

visits = []  # (when, what, did it work?, seconds)
closing = threading.Event()


def visit(what, path):
    started = time.time()
    status, _ = ask(path)
    visits.append((started, what, status == 200, time.time() - started))


def visit_every_second():
    with ThreadPoolExecutor(30) as people:
        while not closing.wait(1 / SPEED):
            people.submit(visit, "shop", "/api/state")
            people.submit(visit, "website", "/")


# ---------- Buying something ----------


def new_purchase(user):
    """Something in the cart, and checked out. Gives the number of the purchase."""
    for path in ("/api/cart/load-1", "/api/cart/checkout"):
        status, _ = ask(path, user, "POST")
        if status != 200:
            raise RuntimeError(f"{path} answered {status}")
    _, state = ask("/api/state", user)
    return next(p["id"] for p in state["purchases"] if p["status"] == "waiting")


def pay(user, purchase):
    return ask(f"/api/purchases/{purchase}/pay", user, "POST", {"card_id": "pm_pretend"}, timeout=40)[0]


def status_of(user, purchase):
    _, state = ask("/api/state", user)
    return next((p["status"] for p in (state or {}).get("purchases", []) if p["id"] == purchase), "unknown")


def times_charged(purchase):
    return sum(charge["purchase"] == purchase for charge in outside("/book")["charges"])


# ---------- Disputes ----------


def guard(copies, must_work=True):
    """OpenShell, which opens the locked rooms. It lives in the other cluster."""
    kubectl("--kubeconfig", os.path.expanduser("~/.kube/sandbox"), "scale", "statefulset", "openshell", "-n", "openshell", f"--replicas={copies}", must_work=must_work)


def say(user, text, timeout=50):
    """One message in the help chat. Gives (status, answer)."""
    status, answer = ask("/api/chat", user, "POST", {"text": text}, timeout)
    return status, (answer or {}).get("messages", [{}])[-1].get("text", "")


def say_until_it_works(user, text, tries=8):
    for _ in range(tries):
        status, answer = say(user, text)
        if status == 200:
            return answer
        wait(5)
    raise RuntimeError(f"the chat did not answer: {status}")


def upload(user, total):
    """Sends a receipt, as a browser would."""
    from disputes import YESTERDAY, pdf

    body = (b'--x\r\nContent-Disposition: form-data; name="files"; filename="receipt.pdf"\r\nContent-Type: application/pdf\r\n\r\n'
            + pdf(["Pretend store", f"Date: {YESTERDAY}", f"TOTAL {total:.2f}"]) + b"\r\n--x--\r\n")
    headers = {"Cookie": f"session=load-{user}", "Content-Type": "multipart/form-data; boundary=x"}
    urllib.request.urlopen(urllib.request.Request(SITE + "/api/chat/files", body, headers, method="POST"), timeout=60).read()


def open_dispute(user, send_receipt=True):
    """A customer whose receipt shows 4 dollars less than we charged."""
    from disputes import YESTERDAY

    ask("/api/chat/new", user, "POST")
    if "I found it" not in say_until_it_works(user, f"Pretend store, {YESTERDAY}, $20.80"):
        raise RuntimeError("the payment was not found")
    say_until_it_works(user, "My receipt shows a lower total")
    if send_receipt:
        upload(user, 16.80)


def refunded(user, minutes=12):
    """Waits until the customer has read that the money is back. True if it was exactly one time."""
    ended = time.time() + minutes * 60 / SPEED
    while time.time() < ended:
        _, chat = ask("/api/chat", user)
        texts = [message["text"] for message in (chat or {}).get("messages", [])]
        times = sum("Done: we refunded $4.00" in text for text in texts)
        if times:
            return times == 1
        wait(5)
    return False


# ---------- What we break ----------


class Scenario:
    """break_it → wait → check → repair → wait. "stays_open": customers should hardly notice."""

    name = real_life = expected = ""
    stays_open = True
    broken_for = 45
    calm_after = 45

    def break_it(self): ...
    def check(self): return []  # [(did it work?, what we looked at)]
    def repair(self): ...
    def check_after(self): return []


def delete(label, *more):
    kubectl("delete", "pods", "-l", label, "--force", "--grace-period=0", "--wait=false", *more)


class OneBackend(Scenario):
    name = "One backend pod crashes"
    real_life = "The program crashes or runs out of memory"
    expected = "The others take over"

    def break_it(self):
        pod = kubectl("get", "pods", "-l", "app=backend", "--field-selector=status.phase=Running", "-o", "name").split()[0]
        kubectl("delete", pod, "--force", "--grace-period=0", "--wait=false")


class AllBackends(Scenario):
    name = "ALL backend pods crash at once"
    real_life = "A bug that hits every pod"
    expected = "The shop closes for a moment and opens again by itself"
    stays_open = False
    broken_for = 90

    def break_it(self): delete("app=backend")


class AllWebsites(Scenario):
    name = "ALL website pods crash at once"
    real_life = "The same, for the pages themselves"
    expected = "The CDN keeps some pages, and the pods come back by themselves"
    stays_open = False
    broken_for = 60

    def break_it(self): delete("app=website")


class Machine(Scenario):
    name = "A whole machine is lost"
    real_life = "Broken hardware, or Google restarts it"
    expected = "Its pods start on other machines"
    stays_open = False
    broken_for = 120
    machine = None

    def break_it(self):
        where = "jsonpath={range .items[*]}{.spec.nodeName}{\"\\n\"}{end}"
        machines = kubectl("get", "pods", "-l", "app=backend", "--field-selector=status.phase=Running", "-o", where).split()
        self.machine = max(set(machines), key=machines.count)
        closed_machines.add(self.machine)
        kubectl("cordon", self.machine, must_work=False)  # if Google does not allow this, its pods are still removed
        delete(SHOP, f"--field-selector=spec.nodeName={self.machine}")

    def repair(self):
        if self.machine:
            kubectl("uncordon", self.machine, must_work=False)
            closed_machines.discard(self.machine)


class WorkersDie(Scenario):
    name = "Workers die while sending orders, 3 times"
    real_life = "A crash in the middle of a job"
    expected = "Another worker finishes the job. Nothing is lost or sent twice"

    def break_it(self):
        for _ in range(3):
            delete("app=worker")
            wait(20)


class NoWorkers(Scenario):
    name = "No worker at all for a minute"
    real_life = "A broken worker version"
    expected = "Orders wait in the line, customers notice nothing"
    broken_for = 60

    def break_it(self): kubectl("annotate", "scaledobject", "worker", "autoscaling.keda.sh/paused-replicas=0", "--overwrite")
    def repair(self): kubectl("annotate", "scaledobject", "worker", "autoscaling.keda.sh/paused-replicas-")


class NoRedis(Scenario):
    name = "Redis is gone, and the job line with it"
    real_life = "Redis crashes. It keeps nothing on disk"
    expected = "Slower, but open. Workers find the paid orders in the database"
    broken_for = 60

    def break_it(self): kubectl("scale", "deployment", "redis", "--replicas=0")

    def check(self):
        return [(ask("/api/search?q=yoga+mat&budget=100", 1902, timeout=30)[0] == 200, "searching works without Redis")]

    def repair(self): kubectl("scale", "deployment", "redis", "--replicas=1")


class NoStore(Scenario):
    name = "The store is down"
    real_life = "The company that delivers has a problem"
    expected = "People can still buy. The orders are sent later"
    broken_for = 60
    calm_after = 75

    def break_it(self): kubectl("scale", "deployment", "pretend-store", "--replicas=0")

    def check(self):
        purchase = new_purchase(1903)
        return [(pay(1903, purchase) == 200, "a customer can pay while the store is down")]

    def repair(self): kubectl("scale", "deployment", "pretend-store", "--replicas=1")


class StoreRepeats(Scenario):
    name = "The store sends every message twice"
    real_life = "Webhooks often arrive more than once"
    expected = "The second message changes nothing"

    def count(self):
        return python_in("backend", "import db, json\nwith db.reading() as d: print(json.dumps(d.execute(\"SELECT COUNT(*) AS n FROM"
                         " (SELECT purchase_id, status FROM delivery_events GROUP BY purchase_id, status HAVING COUNT(*) > 1) AS twice\").fetchone()))")["n"]

    def break_it(self):
        self.again = python_in("pretend-store", "import main, time\nwith main.database() as d: print(d.execute('UPDATE events SET sent = 0 WHERE sent = 1 AND time > %s', (time.time() - 300,)).rowcount)")

    def check(self):
        return [(self.count() == 0, f"{self.again} messages sent again, and none was saved twice")]


class DoubleClick(Scenario):
    name = "Stripe: a customer clicks Pay 10 times at once"
    real_life = "An impatient customer, or a bad connection"
    expected = "One payment"
    broken_for = 5
    calm_after = 5

    def break_it(self):
        self.purchase = new_purchase(1904)
        with ThreadPoolExecutor(10) as fingers:
            self.answers = list(fingers.map(lambda _: pay(1904, self.purchase), range(10)))

    def check(self):
        return [(times_charged(self.purchase) == 1, f"charged {times_charged(self.purchase)} time, {self.answers.count(200)} of 10 clicks accepted"),
                (status_of(1904, self.purchase) == "paid", "the purchase is paid")]


class StripeDown(Scenario):
    name = "Stripe is down"
    real_life = "The payment company has a problem"
    expected = "Paying gives a clear error, the rest works, and paying again later works"

    def break_it(self):
        self.purchase = new_purchase(1905)
        outside("/control?stripe=down", "POST")

    def check(self):
        return [(pay(1905, self.purchase) in (502, 503), "paying gives an error, not a crash"),
                (status_of(1905, self.purchase) == "waiting", "the purchase is still there")]

    def repair(self): outside("/control", "POST")

    def check_after(self):
        return [(pay(1905, self.purchase) == 200, "paying again works"), (times_charged(self.purchase) == 1, "charged once")]


class AnswerLost(Scenario):
    name = "Stripe takes the money, but its answer is lost"
    real_life = "The connection breaks at the worst moment"
    expected = "Trying again does not charge twice, and nobody pays for nothing"
    broken_for = 30

    def break_it(self):
        self.again, self.leaves = new_purchase(1906), new_purchase(1907)
        outside("/control?stripe=lost", "POST")
        pay(1906, self.again)
        pay(1907, self.leaves)  # this customer sees the error and closes the page

    def repair(self): outside("/control", "POST")

    def check_after(self):
        pay(1906, self.again)  # 200, or 409 when a worker has already found out that it is paid
        status, times = status_of(1906, self.again), times_charged(self.again)
        found = [(status == "paid" and times == 1, f"the customer who tries again is charged {times} time. The shop says: {status}")]
        for _ in range(15):  # does the shop find out by itself?
            if status_of(1907, self.leaves) == "paid":
                break
            wait(10)
        return found + [(status_of(1907, self.leaves) == "paid", f"the customer who left has paid. The shop says: {status_of(1907, self.leaves)}")]


class SearchDown(Scenario):
    name = "SerpApi is down"
    real_life = "The search company has a problem, or our plan is used up"
    expected = "Known searches still work, new ones give an error"

    def break_it(self):
        ask("/api/search?q=yoga+mat&budget=100", 1908, timeout=30)  # now it is remembered
        outside("/control?search=down", "POST")

    def check(self):
        known, new = (ask(f"/api/search?q={q}&budget=100", 1908, timeout=30)[0] for q in ("yoga+mat", f"new+{int(time.time())}"))
        return [(known == 200, "a known search works"), (new in (502, 503), "a new search gives an error, not a crash")]

    def repair(self): outside("/control", "POST")


class DatabaseLines(Scenario):
    name = "All database connections are cut"
    real_life = "The database restarts, or the network breaks"
    expected = "The pods connect again by themselves"

    def break_it(self):
        self.cut = python_in("backend", "import db\nwith db.reading() as d: print(d.execute('SELECT COUNT(pg_terminate_backend(pid)) AS n FROM pg_stat_activity"
                             " WHERE usename = current_user AND datname = current_database() AND pid <> pg_backend_pid()').fetchone()['n'])")

    def check(self): return [(self.cut > 0, f"{self.cut} connections were cut")]


class BadVersion(Scenario):
    name = "A broken version is released"
    real_life = "A mistake in a push"
    expected = "The old pods keep working"
    broken_for = 60

    def break_it(self): kubectl("set", "image", "deployment/backend", f"backend={right_image.rsplit(':', 1)[0]}:does-not-exist")
    def repair(self): kubectl("set", "image", "deployment/backend", f"backend={right_image}")


class NewVersion(Scenario):
    name = "A normal new version, while people are shopping"
    real_life = "Every push"
    expected = "Nobody notices"
    broken_for = 120

    def break_it(self): kubectl("rollout", "restart", "deployment/backend")


class Everything(Scenario):
    name = "EVERY pod of the shop crashes at once"
    real_life = "The worst day"
    expected = "Everything comes back by itself, and no order is lost"
    stays_open = False
    broken_for = 150

    def break_it(self): delete(SHOP)


class AgentDies(Scenario):
    name = "ALL agent pods crash while they answer"
    real_life = "A bug, or a bad version of the agent"
    expected = "The shop notices nothing. The customer sends the message again, and the chat goes on where it was"
    broken_for = 60

    def break_it(self):
        from disputes import YESTERDAY

        ask("/api/chat/new", 1920, "POST")
        say_until_it_works(1920, f"Pretend store, {YESTERDAY}, $20.80")
        with ThreadPoolExecutor(1) as customer:
            answer = customer.submit(say, 1920, "How long do refunds take?")
            time.sleep(1.5)
            delete("app=agent")
            self.first = answer.result()[0]

    def check(self):
        again = say_until_it_works(1920, "My receipt shows a lower total", tries=20)
        return [("receipt" in again, f"the chat still knows the payment (the message during the crash got: {self.first or 'no answer'})")]


class ToolsDie(Scenario):
    name = "ALL tools pods of the agent are gone"
    real_life = "The tool server has a bug"
    expected = "The shop notices nothing. The chat says clearly that it must be tried again"
    broken_for = 5
    calm_after = 60

    def break_it(self):
        delete("app=tools")
        self.answers = [say(1921, "How long do refunds take?")[0]]

    def check(self): return [(self.answers[0] in (200, 502, 504), f"a clear answer, not a crash (it said {self.answers[0]})")]
    def check_after(self): return [("From our rules" in say_until_it_works(1921, "How long do refunds take?", 20), "asking again works")]


class ReceiptsDie(Scenario):
    name = "The receipts pods crash while they check a file"
    real_life = "Out of memory, or a machine fails"
    expected = "Another pod checks the file again later. The customer waits longer, but gets the money"
    broken_for = 10
    calm_after = 10

    def break_it(self):
        open_dispute(1922)
        wait(12)
        delete("app=receipts")

    # A crashed upload is taken again after 20 minutes. So we only look that it isn't lost, and the audit does the rest.
    def check(self):
        left = python_in("backend", "import db, json\nwith db.reading() as d: print(json.dumps(d.execute(\"SELECT status, tries FROM uploads WHERE user_id = 1922 ORDER BY id DESC LIMIT 1\").fetchone()))")
        return [(left["status"] in ("waiting", "checking", "done"), f"the upload is not lost ({left['status']}, try {left['tries']})")]


class RoomsClosed(Scenario):
    name = "The locked rooms for receipts are closed"
    real_life = "OpenShell crashes, or the second cluster has a problem"
    expected = "Uploads wait and are tried again. The shop and the chat go on"
    broken_for = 45
    calm_after = 20

    def break_it(self):
        guard(0)
        wait(10)
        open_dispute(1923)

    def check(self): return [("From our rules" in say_until_it_works(1924, "How long do refunds take?"), "the chat still answers questions")]
    def repair(self): guard(1)
    def check_after(self): return [(refunded(1923), "after the repair, the receipt was checked and the money came back once")]


class RefundWorkerDies(Scenario):
    name = "Workers die while they send a refund of a dispute, 3 times"
    real_life = "A crash between Stripe and our database"
    expected = "The money goes back exactly once"
    broken_for = 5

    def break_it(self):
        people = range(1925, 1928)
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(open_dispute, people))
        for _ in range(9):
            delete("app=worker")
            wait(20)
        self.people = people

    def check_after(self): return [(all(refunded(user) for user in self.people), "3 customers got their money, each exactly once")]


class ModelsBusy(Scenario):
    name = "The AI provider says \"too busy\" to every fourth call"
    real_life = "A rush at the provider"
    expected = "The agent tries again by itself. Answers are slower"
    broken_for = 5

    def break_it(self):
        outside("/control?models=busy", "POST")
        with ThreadPoolExecutor(10) as people:
            self.answers = list(people.map(lambda user: say(user, "How long do refunds take?")[0], range(1930, 1940)))

    def check(self): return [(self.answers.count(200) >= 8, f"{self.answers.count(200)} of 10 customers got an answer at the first try")]
    def repair(self): outside("/control", "POST")


class ModelsDown(Scenario):
    name = "The AI provider is down"
    real_life = "The provider has a problem"
    expected = "The chat says so clearly. The shop goes on. Later, the same chat goes on"

    def break_it(self):
        open_dispute(1941, send_receipt=False)
        outside("/control?models=down", "POST")

    def check(self):
        status = say(1941, "How long do refunds take?")[0]
        return [(status in (502, 504), f"a clear \"please try again\" (it said {status})")]

    def repair(self): outside("/control", "POST")

    def check_after(self):
        upload(1941, 16.80)
        return [(refunded(1941), "afterwards, the same dispute was finished")]


SCENARIOS = [AgentDies, ToolsDie, ReceiptsDie, RoomsClosed, RefundWorkerDies, ModelsBusy, ModelsDown, OneBackend, AllBackends, AllWebsites, Machine, WorkersDie, NoWorkers, NoRedis, NoStore, StoreRepeats,
             DoubleClick, StripeDown, AnswerLost, SearchDown, DatabaseLines, BadVersion, NewVersion, Everything]


# ---------- Running and judging ----------


def run(scenario):
    print(f"\n{time.strftime('%H:%M:%S')}  {scenario.name}", flush=True)
    started, checks = time.time(), []
    try:
        try:
            scenario.break_it()
            wait(scenario.broken_for)
            checks += scenario.check()
        finally:
            scenario.repair()
        wait(scenario.calm_after)
        checks += scenario.check_after()
    except Exception as error:  # one failed scenario must not stop the others
        checks.append((False, f"the test itself had a problem: {type(error).__name__} {str(error)[:150]}"))
    ended = time.time()

    seen = [v for v in visits if started <= v[0] < ended]
    failed = [v for v in seen if not v[2]]
    closed = failed[-1][0] - failed[0][0] + 1 if failed else 0
    at_the_end = [v for v in seen if v[0] > ended - 15 / SPEED]
    if scenario.stays_open:
        checks.insert(0, (len(failed) <= len(seen) * 0.03, "customers hardly noticed"))
    seconds = wait_until_complete()  # the next scenario starts with a complete shop
    checks.append((seconds is not None, "all pods are back" if seconds is not None else f"still missing after 7 minutes: {', '.join(missing_parts())}"))
    checks.insert(0, (all(v[2] for v in at_the_end) and bool(at_the_end), "it works again at the end, without help"))
    result = {
        "name": scenario.name, "real_life": scenario.real_life, "expected": scenario.expected, "checks": checks,
        "good": all(good for good, _ in checks), "visits": len(seen), "failed": len(failed), "closed": closed,
        "slowest": max((v[3] for v in seen), default=0),
    }
    print(f"          {'PASS' if result['good'] else 'FAIL'}  {len(failed)} of {len(seen)} visits failed, problems for {closed:.0f} s", flush=True)
    for good, text in checks:
        print(f"            {'ok ' if good else 'NO '} {text}", flush=True)
    return result


def send_customers_home():
    """k6 stops, and we wait until the last clicks are finished. Otherwise a payment that is
    just happening would look like lost money."""
    kubectl("exec", "job/k6", "-c", "k6", "--", "kill", "-INT", "1", must_work=False)
    kubectl("exec", "job/disputes", "--", "python", "-c", "import os, signal; os.kill(1, signal.SIGTERM)", must_work=False)
    wait(60)


def audit():
    """Compares Stripe's cash book with our database. This is where lost money would show up."""
    ours = python_in("backend", """
import db, jobs, json
with db.reading() as d:
    rows = d.execute("SELECT id, status, total, payment_id, delivery_status, updated_at FROM purchases WHERE payment_id NOT LIKE 'pi_seed%' OR status IN ('waiting', 'paying', 'rejected', 'store')").fetchall()
    disputes = d.execute("SELECT id, status, refund_cents FROM disputes").fetchall()
    uploads = {row["status"]: row["n"] for row in d.execute("SELECT status, COUNT(*) AS n FROM uploads GROUP BY status")}
    told = d.execute("SELECT COUNT(*) AS n FROM notifications WHERE text LIKE 'Test payment%'").fetchone()['n']
print(json.dumps({'rows': rows, 'told': told, 'disputes': disputes, 'uploads': uploads, 'waiting': jobs.how_many(jobs.line()), 'given_up': jobs.how_many('failed-' + jobs.line())}))""")
    book = outside("/book")
    if book["name"] != book_name:
        raise RuntimeError("the stand-in for Stripe has restarted, so its cash book is not complete")
    purchases = {row["id"]: row for row in ours["rows"]}
    given_back = set(book["refunds"])
    charged = {}
    for charge in book["charges"]:
        charged.setdefault(charge["purchase"], []).append(charge)
    paid = [row for row in ours["rows"] if row["status"] in ("paid", "refunded")]
    booked = {charge["id"] for charge in book["charges"]}
    sent = {}
    for part in book["parts"]:
        sent.setdefault(part["name"], []).append(part["amount"])
    promised = {f"dispute-{row['id']}": row["refund_cents"] for row in ours["disputes"] if row["status"] in ("approved", "refunded") and row["refund_cents"]}
    problems = {
        "Disputes: refund sent twice": sum(len(amounts) > 1 for amounts in sent.values()),
        "Disputes: refund approved, but not sent": sum(name not in sent for name in promised),
        "Disputes: refund sent without a decision, or the wrong amount": sum(promised.get(name) != amounts[0] for name, amounts in sent.items()),
        "Receipts without a result": sum(ours["uploads"].get(status, 0) for status in ("waiting", "checking", "failed")),
        "Customers charged twice": sum(len([c for c in all_ if c["id"] not in given_back]) > 1 for all_ in charged.values()),
        "Money taken, but the purchase is not paid": sum(
            purchases.get(number, {}).get("status") not in ("paid", "refunded") and any(c["id"] not in given_back for c in all_) for number, all_ in charged.items()),
        "Wrong amount taken": sum(c["amount"] != purchases[n]["total"] for n, all_ in charged.items() if n in purchases for c in all_),
        # Payments from before the cash book was opened can't be in it.
        "Marked as paid, but no money came": sum(row["payment_id"] not in booked and row["updated_at"] > book["opened"] + 5 for row in paid),
        "Paid, but the store never got the order": sum(row["status"] == "paid" and not row["delivery_status"] for row in paid),
        "Payments that hang in the middle": sum(row["status"] == "paying" for row in ours["rows"]),
        "Payment messages missing or doubled": abs(ours["told"] - len(paid)),
    }
    facts = {"Disputes": len(ours["disputes"]), "Refunds of disputes": len(sent), "Receipts checked": ours["uploads"].get("done", 0), "Payments in Stripe's cash book": len(book["charges"]), "Stripe was asked again, and charged only once": sum(c["asked"] > 1 for c in book["charges"]),
             "Paid purchases in our database": len(paid), "Jobs still in the line": ours["waiting"], "Jobs given up after 5 tries": ours["given_up"]}
    return problems, facts


def write_report(results, problems, facts):
    good = sum(result["good"] for result in results)
    lines = ["# Chaos test report", "", f"{time.strftime('%Y-%m-%d %H:%M')} · {os.environ.get('CUSTOMERS', '?')} customers were shopping · **{good} of {len(results)} scenarios passed**", "",
             "## What we broke", "", "| | Scenario | Failed visits | Problems for | Slowest |", "|---|---|---|---|---|"]
    lines += [f"| {'✅' if r['good'] else '❌'} | {r['name']} | {r['failed']} of {r['visits']} | {r['closed']:.0f} s | {r['slowest']:.1f} s |" for r in results]
    lines += ["", "One extra customer opened the shop and the website every second.", "", "## Money and orders", ""]
    if problems is None:
        lines += [f"❌ This could not be checked: {facts}"]
    else:
        lines += ["| | Question | Count |", "|---|---|---|"]
        lines += [f"| {'❌' if n else '✅'} | {question} | {n} |" for question, n in problems.items()]
        lines += [""] + [f"- {fact}: {n}" for fact, n in facts.items()]
    lines += ["", "## Details", ""]
    for r in results:
        lines += [f"### {'✅' if r['good'] else '❌'} {r['name']}", "", f"In real life: {r['real_life']}. Expected: {r['expected']}.", ""]
        lines += [f"- {'✅' if ok else '❌'} {text}" for ok, text in r["checks"]] + [""]
    REPORT.write_text("\n".join(lines) + "\n")
    return "\n".join(lines[: lines.index("## Details")])


def stop(*_):
    raise KeyboardInterrupt


def main():
    global right_image, book_name
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)  # Cloud Shell disconnected
    wanted = " ".join(sys.argv[1:]).lower()
    chosen = [kind() for kind in SCENARIOS if wanted in kind.name.lower()]
    if not chosen:
        sys.exit("No scenario has that in its name:\n  " + "\n  ".join(kind.name for kind in SCENARIOS))
    try:
        outside("/control", "POST")
        book_name = outside("/book")["name"]
    except (RuntimeError, KeyError):
        sys.exit("The stand-ins are too old for this test. Run first: ./loadtest/run.sh start")

    right_image = kubectl("get", "deployment", "backend", "-o", "jsonpath={.spec.template.spec.containers[0].image}")
    if wait_until_complete() is None:
        sys.exit(f"Not started: the shop is not complete. Missing: {', '.join(missing_parts())}")

    visitor = threading.Thread(target=visit_every_second, daemon=True)
    visitor.start()
    results = []
    try:
        normal = Scenario()
        normal.name, normal.real_life, normal.expected = "Nothing is broken", "A normal day, to compare", "Everything works"
        results.append(run(normal))
        for scenario in chosen:
            results.append(run(scenario))
    except KeyboardInterrupt:
        switch_everything_on()
        print("\nStopped early. Everything is switched on again.")
    closing.set()

    switch_everything_on()
    print("\nSending the customers home...", flush=True)
    send_customers_home()
    print("Comparing Stripe's cash book with our database. Late orders and receipts get up to 25 minutes...", flush=True)
    try:
        for _ in range(100):  # a receipt whose pod crashed is taken again after 20 minutes
            problems, facts = audit()
            late = ("Paid, but the store never got the order", "Payments that hang in the middle", "Disputes: refund approved, but not sent", "Receipts without a result")
            if not any(problems[name] for name in late):
                break
            wait(15)
    except Exception as error:
        problems, facts = None, str(error)[:200]
    print("\n" + write_report(results, problems, facts))
    print(f"The whole report: {REPORT}")


if __name__ == "__main__":
    main()
