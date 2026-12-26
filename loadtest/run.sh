#!/bin/bash
# Load test through the real load balancer, in Cloud Shell:
#   ./loadtest/run.sh start         make 3 test pods and the pretend users
#   ./loadtest/run.sh watch         show live which pods and machines do the work (second tab)
#   ./loadtest/run.sh go 100        send 100 pretend users for about 4 minutes, then show the report
#   ./loadtest/run.sh go 100 1      the same with only 1 pod (or any other number)
#   ./loadtest/run.sh stop          delete the test pods, so they cost nothing
set -euo pipefail
cd "$(dirname "$0")"

save-files() {
  kubectl create configmap loadtest-files --from-file=fake_search.py --from-file=users.js \
    --dry-run=client -o yaml | kubectl apply -f -
}

entrance() { kubectl get gateway entrance -o jsonpath='{.status.addresses[0].value}'; }

case "${1:-}" in
  start)
    save-files
    image=$(kubectl get deployment backend -o jsonpath='{.spec.template.spec.containers[0].image}')
    sed "s|BACKEND_IMAGE|$image|" test-site.yaml | kubectl apply -f -
    kubectl rollout status deployment/fake-search --timeout=10m
    kubectl rollout status deployment/backend-test --timeout=10m
    kubectl exec -i deployment/backend-test -- python - < seed.py
    address=$(entrance)
    echo "Waiting for the load balancer to know the test pods. This can take 5 to 10 minutes..."
    good=0
    until [ $good -ge 5 ]; do # five good answers in a row
      if curl -sf -m 5 -o /dev/null -H "Host: loadtest.internal" "http://$address/api/health"; then good=$((good + 1)); else good=0; fi
      sleep 3
    done
    echo "Ready. Open a second tab for: ./loadtest/run.sh watch"
    echo "Then here: ./loadtest/run.sh go 100"
    ;;
  watch) exec python3 watch.py "${2:-backend-test}" ;;
  go)
    users=${2:-10}
    pods=${3:-3}
    save-files
    kubectl scale deployment backend-test --replicas="$pods"
    kubectl rollout status deployment/backend-test --timeout=10m
    kubectl delete job k6 --ignore-not-found
    sed -e "s|HOW_MANY|$users|" -e "s|ENTRANCE|$(entrance)|" k6.yaml | kubectl apply -f -
    echo "Sending $users pretend users to $pods pods. The report comes in about 5 minutes."
    # Kubernetes needs a moment to create the pod.
    until kubectl get pods -l job-name=k6 -o name 2>/dev/null | grep -q pod; do sleep 2; done
    kubectl wait --for=condition=ready pod -l job-name=k6 --timeout=10m
    # Measure while everyone is there.
    (sleep 200; echo "--- CPU and memory while busy"; kubectl top pods -l part-of=loadtest) &
    kubectl logs -f job/k6
    ;;
  stop)
    kubectl delete httproute,gcptrafficdistributionpolicy,gcpbackendpolicy,healthcheckpolicy -l part-of=loadtest
    kubectl delete deployment,service,job -l part-of=loadtest
    kubectl delete configmap loadtest-files --ignore-not-found
    ;;
  *) sed -n '2,7p' run.sh ;;
esac
