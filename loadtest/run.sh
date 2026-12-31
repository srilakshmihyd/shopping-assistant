#!/bin/bash
# Load test of our own site: the same pods, machines, load balancer and database server.
# In Cloud Shell:
#   ./loadtest/run.sh start      put the site into test mode, with 3,000 pretend customers
#   ./loadtest/run.sh watch      show live which pods and machines do the work (second tab)
#   ./loadtest/run.sh smoke      10 customers for 1 minute: does everything work?
#   ./loadtest/run.sh load       500 customers for 15 minutes: a normal busy day
#   ./loadtest/run.sh spike      2,100 customers within one minute (add a number to change it)
#   ./loadtest/run.sh stress     1,000 more every 3 minutes, up to 5,000: where is the limit?
#   ./loadtest/run.sh soak       500 customers for an hour: does something slowly get worse?
#   ./loadtest/run.sh disputes 500 20   customers with a dispute: 500 an hour, for 20 minutes (chat, receipt, decision, refund)
#   ./loadtest/run.sh mixed 2000 500 20 a busy day: 2,000 shoppers, and 500 disputes an hour, for 20 minutes
#   ./loadtest/run.sh chaos      break 24 things while 500 customers are shopping, and write a report (about an hour)
#   ./loadtest/run.sh chaos agent    only the scenarios with "agent" in their name
#   ./loadtest/run.sh all        smoke, spike, stress and chaos, one after another (about an hour and a half)
#   ./loadtest/run.sh report     show the last report again
#   ./loadtest/run.sh slow-store 5   the pretend store needs 5 seconds for each order (0 = normal)
#   ./loadtest/run.sh stop       back to normal
#
# Test mode means: the database "shop_test" instead of "shop", and stand-ins for
# SerpApi, Stripe and the AI models. The locked rooms are the real ones (./cloud.sh sandbox-on). Real data is not touched. Real visitors see the test data until "stop".
set -euo pipefail
cd "$(dirname "$0")"
export KUBECONFIG=$HOME/.kube/config # always the shop's cluster, whatever this tab is used for

# All programs that use the database. They must go into test mode together.
PROGRAMS="deployment/backend deployment/worker deployment/agent deployment/tools deployment/receipts"

save-files() {
  kubectl create configmap loadtest-files --from-file=outside.py --from-file=users.js --from-file=listeners.py --from-file=disputes.py \
    --dry-run=client -o yaml | kubectl apply -f -
}

live-image() { kubectl get deployment backend -o jsonpath='{.spec.template.spec.containers[0].image}'; }

entrance() { kubectl get gateway entrance -o jsonpath='{.status.addresses[0].value}'; }

in-test-mode() { # only the test database knows this customer
  curl -s -m 10 -H "Cookie: session=load-1" "http://$(entrance)/api/state" | grep -q user1@example.com
}

agent-in-test-mode() { [ "$(curl -s -m 10 -o /dev/null -w '%{http_code}' -H "Cookie: session=load-1" "http://$(entrance)/api/chat")" = 200 ]; }

forget-searches() { # only those of the test database, so every test starts with the same work
  kubectl exec deployment/redis -- redis-cli EVAL \
    "local names = redis.call('KEYS', 'search:shop_test:*') for _, name in ipairs(names) do redis.call('DEL', name) end return #names" 0
}

run-test() { # how many customers, seconds until all have arrived, seconds that they stay
  in-test-mode || { echo "The site is not in test mode. Run first: ./loadtest/run.sh start"; exit 1; }
  echo "Forgetting the searches of earlier tests:"
  forget-searches
  save-files
  kubectl delete job k6 --ignore-not-found
  sed -e "s|HOW_MANY|$1|" -e "s|ALL_STAGES|${STAGES:-$2s:$1 $3s:$1}|" -e "s|STEP_SIZE|${STEP:-0}|" \
    -e "s|ARRIVE_SECONDS|$2|" -e "s|ALL_SECONDS|$(($2 + $3 + 10))|" \
    -e "s|ENTRANCE|$(entrance)|" -e "s|BACKEND_IMAGE|$(live-image)|" k6.yaml | kubectl apply -f -
  echo "Sending $1 pretend customers. The report comes in about $((($2 + $3) / 60 + 1)) minutes."
  echo "If Cloud Shell disconnects, the test goes on. Later: ./loadtest/run.sh report"
  # Kubernetes needs a moment to create the pod.
  until kubectl get pods -l job-name=k6 -o name 2>/dev/null | grep -q pod; do sleep 2; done
  kubectl wait --for=condition=ready pod -l job-name=k6 --timeout=10m
  # Measure while everyone is there.
  (sleep $(($2 + $3 * 3 / 4)); echo "--- CPU and memory while busy"; kubectl top pods) &
  kubectl logs -f job/k6 -c k6
  kubectl logs -f job/k6 -c listeners
}

start-disputes() { # how many an hour, for how many minutes
  # Customers 2001 to 3000, so they are never the same people as the shoppers. Each run takes the next ones,
  # because each pretend payment can be disputed only once.
  first=$(kubectl exec deployment/backend -- python -c "import db
with db.reading() as d: print(d.execute('SELECT COALESCE(MAX(user_id), 2000) + 1 AS n FROM disputes WHERE user_id > 2000').fetchone()['n'])")
  save-files
  kubectl delete job disputes --ignore-not-found
  sed -e "s|HOW_MANY|$1|" -e "s|HOW_LONG|$2|" -e "s|WHO_FIRST|$first|" -e "s|ENTRANCE|$(entrance)|" -e "s|BACKEND_IMAGE|$(live-image)|" \
    disputes.yaml | kubectl apply -f -
  until kubectl get pods -l job-name=disputes -o name 2>/dev/null | grep -q pod; do sleep 2; done
  kubectl wait --for=condition=ready pod -l job-name=disputes --timeout=10m
}

show-size() { # every 30 seconds: how many pods, rooms and machines
  while sleep 30; do
    rooms=$(KUBECONFIG=$HOME/.kube/sandbox kubectl get pods -n openshell --no-headers 2>/dev/null | grep -c "^default--receipt" || true)
    machines=$(KUBECONFIG=$HOME/.kube/sandbox kubectl get nodes --no-headers 2>/dev/null | wc -l | tr -d ' ')
    kubectl get deployment agent tools receipts --no-headers 2>/dev/null |
      awk -v r="$rooms" -v m="$machines" '{printf "%s %s  ", $1, $2} END {printf "locked rooms %s  sandbox machines %s\n", r, m}' | sed "s|^|        $(date +%H:%M:%S)  |"
  done
}

mixed() { # shoppers at the same time, disputes an hour, minutes
  shoppers=$(mktemp)
  arrive=$(($1 * 60 / 500)) # 500 more every minute, like a day that gets busy
  run-test "$1" "$arrive" $(($3 * 60 + 240)) > "$shoppers" 2>&1 &
  echo "$1 shoppers are coming within $((arrive / 60)) minutes. Then come the customers with a dispute."
  sleep $((arrive + 20))
  disputes "$2" "$3" || true
  echo "What the shoppers saw:"
  kubectl exec job/k6 -c k6 -- kill -INT 1 || true
  sleep 20
  kubectl logs job/k6 -c k6 --tail=60 | grep -E "http_req_failed|checks_succeeded|step:" || true
}

disputes() {
  in-test-mode && agent-in-test-mode || { echo "The site is not in test mode. Run first: ./loadtest/run.sh start"; exit 1; }
  KUBECONFIG=$HOME/.kube/sandbox kubectl get pods -n openshell >/dev/null || { echo "The locked rooms are off. Run first: ./cloud.sh sandbox-on"; exit 1; }
  start-disputes "$1" "$2"
  echo "$1 disputes an hour for $2 minutes. If Cloud Shell disconnects, the test goes on: kubectl logs job/disputes"
  show-size &
  size=$!
  trap 'kill $size 2>/dev/null || true' EXIT
  kubectl logs -f job/disputes
}

chaos() { # the breaking itself is in chaos.py
  in-test-mode || { echo "The site is not in test mode. Run first: ./loadtest/run.sh start"; exit 1; }
  trap : INT # after Ctrl+C, chaos.py first repairs everything
  customers=$(mktemp)
  run-test 500 60 4800 > "$customers" 2>&1 &
  start-disputes 200 75 >/dev/null &
  echo "500 customers are coming. We start in 2 minutes, when they are all shopping."
  sleep 120
  ENTRANCE=$(entrance) CUSTOMERS=500 python3 chaos.py "$@" || true
  echo "What the 500 customers saw, everything together:"
  kubectl logs job/k6 -c k6 --tail=60 | grep -E "http_req_failed|checks_succeeded|step:page|step:pay" || true
  echo "What the customers with a dispute saw:"
  kubectl logs job/disputes --tail=45 || true
  kubectl delete job k6 disputes --ignore-not-found
}

passed() { # did the last test reach its goals?
  for _ in {1..12}; do
    [ "$(kubectl get job k6 -o jsonpath='{.status.succeeded}')" != 1 ] || return 0
    [ "$(kubectl get job k6 -o jsonpath='{.status.failed}')" != 1 ] || return 1
    sleep 5
  done
  return 1
}

wait-until-quiet() { # every test starts with the same number of pods
  echo "Waiting until the extra pods are gone (5 to 10 minutes)..."
  for _ in {1..40}; do
    [ "$(kubectl get deployment backend -o jsonpath='{.spec.replicas}')" -gt 4 ] || return 0
    sleep 15
  done
}

wait-for-site() {
  for program in $PROGRAMS; do kubectl rollout status "$program" --timeout=12m; done
}

case "${1:-}" in
  start)
    save-files
    sed "s|BACKEND_IMAGE|$(live-image)|" outside.yaml | kubectl apply -f -
    kubectl rollout restart deployment/outside # an empty cash book, and the newest outside.py
    kubectl rollout status deployment/outside --timeout=10m
    # shellcheck disable=SC2086
    kubectl set env $PROGRAMS DB_NAME=shop_test OPENROUTER_API_KEY=pretend \
      READER_URL=http://outside:8002/v1 BRAIN_URL=http://outside:8002/v1 QWEN_URL=http://outside:8002/v1 EMBED_URL=http://outside:8002/v1 RERANK_URL=http://outside:8002/v1 \
      SERPAPI_URL=http://outside:8002/search SERPAPI_KEY=pretend SERPAPI_PER_DAY=1000000 \
      STRIPE_URL=http://outside:8002/v1 STRIPE_SECRET_KEY=sk_test_pretend
    wait-for-site
    if ! kubectl exec deployment/backend -- python -c \
      "import payments, stores, policy_tables; assert 'outside' in payments.STRIPE_URL and 'outside' in stores.SERPAPI_URL"; then
      echo "The live version is too old for this test. Wait until the build is green, then try again."
      exec ./run.sh stop
    fi
    kubectl exec -i deployment/backend -- python - < seed.py
    until in-test-mode && agent-in-test-mode; do echo "Waiting for the site..."; sleep 5; done
    echo "Ready: your site is in TEST MODE."
    echo "Second tab: ./loadtest/run.sh watch     Then here: ./loadtest/run.sh smoke"
    echo "When you are finished: ./loadtest/run.sh stop"
    ;;
  watch) exec python3 watch.py "${2:-backend}" ;;
  smoke) run-test "${2:-10}" 10 50 ;;
  load) run-test "${2:-500}" 300 600 ;;
  spike | go) run-test "${2:-2100}" 60 180 ;;
  soak) run-test "${2:-500}" 120 3600 ;;
  stress)
    most=${2:-5000}
    stages=""
    for ((size = 1000; size <= most; size += 1000)); do stages+="60s:$size 120s:$size "; done
    STAGES="${stages% }" STEP=1000 run-test "$most" $((most / 1000 * 180 - 120)) 120
    ;;
  mixed) mixed "${2:-2000}" "${3:-500}" "${4:-20}" ;;
  disputes) disputes "${2:-500}" "${3:-20}" ;;
  chaos) chaos "${@:2}" ;;
  all)
    ./run.sh smoke
    passed || { echo "Stopped: the smoke test failed."; exit 1; }
    ./run.sh spike
    passed || { echo "Stopped: the spike test did not reach its goals. Fix that first."; exit 1; }
    wait-until-quiet
    ./run.sh stress # it may fail: we are looking for the limit
    wait-until-quiet
    ./run.sh chaos
    ;;
  report)
    kubectl logs job/k6 -c k6 --tail=80
    kubectl logs job/k6 -c listeners --tail=1
    ;;
  slow-store)
    in-test-mode || { echo "The site is not in test mode. Run first: ./loadtest/run.sh start"; exit 1; }
    kubectl set env deployment/pretend-store SLOW_SECONDS="${2:-5}"
    kubectl rollout status deployment/pretend-store --timeout=10m
    echo "The pretend store now needs ${2:-5} more seconds for each order."
    ;;
  stop)
    kubectl set env deployment/pretend-store SLOW_SECONDS-
    # A minus at the end removes a setting, so the pods use the real ones again.
    # shellcheck disable=SC2086
    kubectl set env $PROGRAMS DB_NAME- SERPAPI_URL- SERPAPI_KEY- SERPAPI_PER_DAY- STRIPE_URL- STRIPE_SECRET_KEY- \
      OPENROUTER_API_KEY- READER_URL- BRAIN_URL- QWEN_URL- EMBED_URL- RERANK_URL-
    wait-for-site
    kubectl delete deployment,service,job -l part-of=loadtest
    kubectl delete configmap loadtest-files --ignore-not-found
    if in-test-mode || agent-in-test-mode; then echo "STILL IN TEST MODE. Run stop again."; exit 1; fi
    echo "Your site is back to normal."
    ;;
  *) sed -n '2,19p' run.sh ;;
esac
