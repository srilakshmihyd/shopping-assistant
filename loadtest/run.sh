#!/bin/bash
# Load test, in Cloud Shell:
#   ./loadtest/run.sh start      make the test copy of the backend and the pretend users
#   ./loadtest/run.sh go 100     send 100 pretend users for about 4 minutes, then show the report
#   ./loadtest/run.sh stop       delete the test copy, so it costs nothing
set -euo pipefail
cd "$(dirname "$0")"

save-files() {
  kubectl create configmap loadtest-files --from-file=fake_search.py --from-file=users.js \
    --dry-run=client -o yaml | kubectl apply -f -
}

case "${1:-}" in
  start)
    save-files
    image=$(kubectl get deployment backend -o jsonpath='{.spec.template.spec.containers[0].image}')
    sed "s|BACKEND_IMAGE|$image|" test-site.yaml | kubectl apply -f -
    kubectl rollout status deployment/fake-search --timeout=10m
    kubectl rollout status deployment/backend-test --timeout=10m
    kubectl exec -i deployment/backend-test -- python - < seed.py
    echo "Ready. Next: ./loadtest/run.sh go 10"
    ;;
  go)
    users=${2:-10}
    save-files
    kubectl delete job k6 --ignore-not-found
    sed "s|HOW_MANY|$users|" k6.yaml | kubectl apply -f -
    echo "Sending $users pretend users. The report comes in about 5 minutes."
    # Kubernetes needs a moment to create the pod.
    until kubectl get pods -l job-name=k6 -o name | grep -q pod; do sleep 2; done
    kubectl wait --for=condition=ready pod -l job-name=k6 --timeout=10m
    # Measure while everyone is there.
    (sleep 200; echo "--- CPU and memory while busy"; kubectl top pods -l part-of=loadtest) &
    kubectl logs -f job/k6
    ;;
  stop)
    kubectl delete deployment,service,job -l part-of=loadtest
    kubectl delete configmap loadtest-files --ignore-not-found
    ;;
  *) sed -n '2,5p' "$0" ;;
esac
