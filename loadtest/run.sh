#!/bin/bash
# Load test of our own site: the same pods, machines, load balancer and database server.
# In Cloud Shell:
#   ./loadtest/run.sh start      put the site into test mode, with 2,000 pretend customers
#   ./loadtest/run.sh watch      show live which pods and machines do the work (second tab)
#   ./loadtest/run.sh smoke      10 customers for 1 minute: does everything work?
#   ./loadtest/run.sh load       500 customers for 15 minutes: a normal busy day
#   ./loadtest/run.sh spike      2,100 customers within one minute (add a number to change it)
#   ./loadtest/run.sh stress     1,000 more every 3 minutes, up to 5,000: where is the limit?
#   ./loadtest/run.sh soak       500 customers for an hour: does something slowly get worse?
#   ./loadtest/run.sh chaos      break 17 things while 500 customers are shopping, and write a report (about 45 minutes)
#   ./loadtest/run.sh all        smoke, spike, stress and chaos, one after another (about an hour and a half)
#   ./loadtest/run.sh report     show the last report again
#   ./loadtest/run.sh slow-store 5   the pretend store needs 5 seconds for each order (0 = normal)
#   ./loadtest/run.sh stop       back to normal
#
# Test mode means: the database "shop_test" instead of "shop", and stand-ins for
# SerpApi and Stripe. Real data is not touched. Real visitors see the test data until "stop".
set -euo pipefail
cd "$(dirname "$0")"

save-files() {
  kubectl create configmap loadtest-files --from-file=outside.py --from-file=users.js --from-file=listeners.py \
    --dry-run=client -o yaml | kubectl apply -f -
}

live-image() { kubectl get deployment backend -o jsonpath='{.spec.template.spec.containers[0].image}'; }

entrance() { kubectl get gateway entrance -o jsonpath='{.status.addresses[0].value}'; }

in-test-mode() { # only the test database knows this customer
  curl -s -m 10 -H "Cookie: session=load-1" "http://$(entrance)/api/state" | grep -q user1@example.com
}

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

chaos() { # the breaking itself is in chaos.py
  in-test-mode || { echo "The site is not in test mode. Run first: ./loadtest/run.sh start"; exit 1; }
  customers=$(mktemp)
  run-test 500 60 3600 > "$customers" 2>&1 &
  echo "500 customers are coming. We start in 2 minutes, when they are all shopping."
  sleep 120
  ENTRANCE=$(entrance) CUSTOMERS=500 python3 chaos.py "$@" || true
  # The customers may go home now. k6 then writes its report.
  kubectl exec job/k6 -c k6 -- kill -INT 1 || true
  sleep 20
  echo "What the 500 customers saw, everything together:"
  kubectl logs job/k6 -c k6 --tail=60 | grep -E "http_req_failed|checks_succeeded|step:page|step:pay" || true
  kubectl delete job k6 --ignore-not-found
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
  kubectl rollout status deployment/backend --timeout=10m
  kubectl rollout status deployment/worker --timeout=10m
}

case "${1:-}" in
  start)
    save-files
    sed "s|BACKEND_IMAGE|$(live-image)|" outside.yaml | kubectl apply -f -
    kubectl rollout restart deployment/outside # an empty cash book, and the newest outside.py
    kubectl rollout status deployment/outside --timeout=10m
    kubectl set env deployment/backend deployment/worker DB_NAME=shop_test \
      SERPAPI_URL=http://outside:8002/search SERPAPI_KEY=pretend SERPAPI_PER_DAY=1000000 \
      STRIPE_URL=http://outside:8002/v1 STRIPE_SECRET_KEY=sk_test_pretend
    wait-for-site
    if ! kubectl exec deployment/backend -- python -c \
      "import payments, stores; assert 'outside' in payments.STRIPE_URL and 'outside' in stores.SERPAPI_URL"; then
      echo "The live version is too old for this test. Wait until the build is green, then try again."
      exec ./run.sh stop
    fi
    kubectl exec -i deployment/backend -- python - < seed.py
    until in-test-mode; do echo "Waiting for the site..."; sleep 5; done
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
    kubectl set env deployment/backend deployment/worker DB_NAME- SERPAPI_URL- SERPAPI_KEY- SERPAPI_PER_DAY- STRIPE_URL- STRIPE_SECRET_KEY-
    wait-for-site
    kubectl delete deployment,service,job -l part-of=loadtest
    kubectl delete configmap loadtest-files --ignore-not-found
    if in-test-mode; then echo "STILL IN TEST MODE. Run stop again."; exit 1; fi
    echo "Your site is back to normal."
    ;;
  *) sed -n '2,15p' run.sh ;;
esac
