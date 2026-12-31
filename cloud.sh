#!/bin/bash
# All our Google Cloud steps, saved in one place.
#
#   ./cloud.sh              show the list of commands
#   ./cloud.sh status       run just one of them
#
# To add a new step: copy a block below, change its name and its "##" line.
# Never write passwords, keys or your email in this file. It is public on GitHub.

set -euo pipefail

PROJECT=deplymentagent
REGION=us-central1
DB=shop-db
CLUSTER=shop
IMAGES=$REGION-docker.pkg.dev/$PROJECT/shop
GITHUB_OWNER=srilakshmihyd
GITHUB_REPO=shopping-assistant

ask() { # stop unless the answer is y
  read -r -p "$1 Continue? (y/n) " answer
  [ "$answer" = y ] || { echo "Stopped. Nothing was changed."; exit 1; }
}

# ---------- Start here ----------

## login: sign in with the right account and choose the project
login() {
  read -r -p "Which Google account owns this project? " account
  gcloud auth login "$account"
  gcloud config set project "$PROJECT"
}

## status: show what exists now, and so what may cost money
status() {
  echo "Account: $(gcloud config get-value account 2>/dev/null)"
  echo "--- Clusters"; gcloud container clusters list
  echo "--- Databases"; gcloud sql instances list
  echo "--- Latest builds"; gcloud builds list --region="$REGION" --limit=3
}

## services: turn on the Google services we use (once per project)
services() {
  gcloud services enable container.googleapis.com sqladmin.googleapis.com \
    artifactregistry.googleapis.com cloudbuild.googleapis.com
}

# ---------- Database ----------

## db-create: create the database server, databases and user (COSTS MONEY)
db-create() {
  ask "This creates a database server that costs money while it is on."
  gcloud sql instances create "$DB" --database-version=POSTGRES_16 --edition=enterprise \
    --tier=db-f1-micro --region="$REGION" --storage-size=10GB --ssl-mode=ENCRYPTED_ONLY
  for name in shop pretend_store shop_test; do
    gcloud sql databases create "$name" --instance="$DB"
  done
  db-password
}

## db-password: create the database user, or change its password
db-password() {
  read -r -s -p "New password for shopuser (letters and numbers): " password; echo
  action=create
  if gcloud sql users list --instance="$DB" --format='value(name)' | grep -qx shopuser; then
    action=set-password
  fi
  gcloud sql users "$action" shopuser --instance="$DB" --password="$password"
}

## db-on: switch the database on
db-on() { gcloud sql instances patch "$DB" --activation-policy=ALWAYS; }

## db-off: switch the database off to save money (your data is kept)
db-off() { gcloud sql instances patch "$DB" --activation-policy=NEVER; }

## db-open: open the database and type SQL (leave with \q)
db-open() { gcloud sql connect "$DB" --user=shopuser --database=shop; }

## db-allow: let one computer connect. Example: ./cloud.sh db-allow 1.2.3.4
db-allow() {
  [ -n "${1:-}" ] || { echo "Add the address. Find it on your Mac with: curl -4 ifconfig.me"; exit 1; }
  gcloud sql instances patch "$DB" --authorized-networks="$1/32"
}

# ---------- Images ----------

## images-create: create the storage for Docker images (once)
images-create() {
  gcloud artifacts repositories create shop --repository-format=docker --location="$REGION"
}

## images-list: show the images we have
images-list() { gcloud artifacts docker images list "$IMAGES" --include-tags; }

## trigger-create: build on every push (connect GitHub in the browser first)
trigger-create() {
  number=$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')
  gcloud builds triggers create github --name=build-on-push --region="$REGION" \
    --repo-owner="$GITHUB_OWNER" --repo-name="$GITHUB_REPO" \
    --branch-pattern='^main$' --build-config=cloudbuild.yaml \
    --service-account="projects/$PROJECT/serviceAccounts/$number-compute@developer.gserviceaccount.com"
}

## build-now: start a build without pushing
build-now() { gcloud builds triggers run build-on-push --region="$REGION" --branch=main; }

# ---------- Kubernetes ----------

## cluster-create: create the Kubernetes cluster (COSTS MONEY)
cluster-create() {
  ask "This creates a cluster that costs money until you delete it."
  gcloud container clusters create-auto "$CLUSTER" --region="$REGION"
}

## cluster-connect: point kubectl at our cluster
cluster-connect() { gcloud container clusters get-credentials "$CLUSTER" --region="$REGION"; }

## cluster-delete: delete the cluster and everything running in it
cluster-delete() {
  ask "This deletes the cluster '$CLUSTER' and everything running in it."
  gcloud container clusters delete "$CLUSTER" --region="$REGION" --quiet
}

## flow: draw the machines, the pods, and where the requests went
flow() { python3 flow.py "$@"; }

## grafana: look at the dashboard (then use Web Preview, port 8080)
grafana() {
  echo "Press Web Preview at the top right, then 'Preview on port 8080'. Ctrl+C stops it."
  kubectl port-forward deployment/grafana 8080:3000
}

## keda-install: install KEDA, which adds pods by requests and by waiting jobs (once per cluster)
keda-install() {
  helm repo add kedacore https://kedacore.github.io/charts
  helm repo update kedacore
  helm upgrade --install keda kedacore/keda --version 2.21.2 --namespace keda --create-namespace --wait --timeout 15m
  kubectl get pods -n keda
}

## night: switch everything off to save money. Data, link and passwords stay
night() {
  if kubectl get deployment outside >/dev/null 2>&1; then ./loadtest/run.sh stop; fi
  # Tell KEDA to keep its pods at 0, or it would start them again.
  kubectl annotate scaledobject --all autoscaling.keda.sh/paused-replicas=0 --overwrite
  kubectl scale deployment --all --replicas=0
  db-off || echo "The database may need a few more minutes to stop. That is fine."
  if gcloud container clusters describe sandbox --zone="$SANDBOX_ZONE" >/dev/null 2>&1; then
    echo "The cluster 'sandbox' is still on and costs about 6 dollars a day. To delete it: ./cloud.sh sandbox-off"
  fi
}

## morning: switch everything on again
morning() {
  db-on || true
  until [ "$(gcloud sql instances describe "$DB" --format='value(state)')" = RUNNABLE ]; do
    echo "Waiting for the database..."; sleep 15
  done
  cluster-connect
  kubectl annotate scaledobject --all autoscaling.keda.sh/paused-replicas-
  kubectl scale deployment website backend agent tools --replicas=2
  kubectl scale deployment worker receipts pretend-store redis grafana prometheus --replicas=1
  for part in redis tools agent backend website worker receipts pretend-store; do
    kubectl rollout status "deployment/$part" --timeout=10m
  done
  echo "Good morning! Your shop is open."
}

# ---------- The help agent ----------

## tools-key: make the secret key that signs the passes for the agent's tools (once)
tools-key() {
  if [ -n "$(kubectl get secret shop-secrets -o jsonpath='{.data.TOOLS_KEY}')" ]; then
    echo "There is already a key. Nothing was changed."
    return
  fi
  key=$(openssl rand -hex 32)
  kubectl patch secret shop-secrets --type merge -p "{\"stringData\":{\"TOOLS_KEY\":\"$key\"}}"
  echo "Made. Nobody needs to see it. New pods read it when they start."
}

## agent-email: choose which account is the human agent (decides about disputes)
agent-email() {
  read -r -p "Email of the human agent's account in the shop: " email
  kubectl patch secret shop-secrets --type merge -p "{\"stringData\":{\"AGENT_EMAILS\":\"$email\"}}"
  kubectl rollout restart deployment backend
  kubectl rollout status deployment backend --timeout=10m
}

# ---------- Our own models on rented GPUs (see gpu/), instead of OpenRouter ----------

## own-models: the agent asks our own GPUs. Back with: ./cloud.sh openrouter
own-models() {
  echo "The id of a pod is in Runpod under its name, like w2agu6u315fpa6."
  read -r -p "Id of the pod with the 2 GPUs (GPT-OSS): " gpt
  read -r -p "Id of the pod with Qwen: " qwen
  read -r -s -p "Password of the models (you don't see it while you paste): " password; echo
  for pod in "$gpt" "$qwen"; do
    # An empty request with the right password: the model complains about the request (400 or 422), not about the password (401).
    code=$(curl -s -o /dev/null -m 20 -w '%{http_code}' -X POST "https://$pod-8888.proxy.runpod.net/v1/chat/completions" \
      -H "Content-Type: application/json" -H @<(echo "Authorization: Bearer $password") -d '{}') || true
    case $code in
      400 | 422) echo "$pod: ready" ;;
      401) echo "$pod: the password is wrong. Nothing was changed."; exit 1 ;;
      *) echo "$pod doesn't answer (code $code). Nothing was changed."; exit 1 ;;
    esac
  done
  kubectl create secret generic own-models --dry-run=client -o yaml --from-file=BRAIN_KEY=<(printf %s "$password") --from-file=QWEN_KEY=<(printf %s "$password") \
    --from-literal=BRAIN_URL="https://$gpt-8888.proxy.runpod.net/v1" --from-literal=BRAIN_MODEL=trained \
    --from-literal=QWEN_URL="https://$qwen-8888.proxy.runpod.net/v1" --from-literal=QWEN_MODEL=qwen | kubectl apply -f -
  kubectl set env deployment/agent deployment/receipts --from=secret/own-models
  kubectl rollout status deployment/agent --timeout=10m
  kubectl rollout status deployment/receipts --timeout=10m
  echo "The agent uses your own models now. Before you stop the GPU pods: ./cloud.sh openrouter"
}

## openrouter: the agent asks OpenRouter again. Do this BEFORE you stop the GPU pods
openrouter() {
  kubectl set env deployment/agent deployment/receipts BRAIN_URL- BRAIN_MODEL- BRAIN_KEY- QWEN_URL- QWEN_MODEL- QWEN_KEY-
  kubectl delete secret own-models --ignore-not-found
  kubectl rollout status deployment/agent --timeout=10m
  kubectl rollout status deployment/receipts --timeout=10m
  echo "The agent uses OpenRouter again. Now you can stop the GPU pods."
}

# ---------- Receipts: private storage, and the cluster with the locked rooms ----------

## evidence-storage: create the private storage for customers' receipts (once)
evidence-storage() {
  bucket="gs://$PROJECT-evidence"
  gcloud storage buckets describe "$bucket" >/dev/null 2>&1 ||
    gcloud storage buckets create "$bucket" --location="$REGION" --uniform-bucket-level-access --public-access-prevention
  # Google deletes every receipt after 90 days.
  rules=$(mktemp)
  echo '{"rule": [{"action": {"type": "Delete"}, "condition": {"age": 90}}]}' > "$rules"
  gcloud storage buckets update "$bucket" --lifecycle-file="$rules"
  rm "$rules"
  # The shop's pods may add and read receipts, but not delete or change them.
  number=$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')
  pods="principal://iam.googleapis.com/projects/$number/locations/global/workloadIdentityPools/$PROJECT.svc.id.goog/subject/ns/default/sa/default"
  for role in objectCreator objectViewer; do
    gcloud storage buckets add-iam-policy-binding "$bucket" --member="$pods" --role="roles/storage.$role" >/dev/null
  done
  echo "Ready: $bucket"
}

SANDBOX_ZONE=us-central1-a
# At most. Google adds one when a locked room finds no space, and removes it later. A machine has room for
# about 6. Few big machines instead of many small ones, because our Google limit is on disk space (500 GB).
SANDBOX_MACHINES=3
SANDBOX_KUBE=$HOME/.kube/sandbox  # its own file, so a command for one cluster never hits the other

## sandbox-on: create the cluster with the locked rooms, and connect it to the shop (COSTS MONEY)
sandbox-on() {
  if gcloud container clusters describe sandbox --zone="$SANDBOX_ZONE" >/dev/null 2>&1; then
    KUBECONFIG=$SANDBOX_KUBE gcloud container clusters get-credentials sandbox --zone="$SANDBOX_ZONE"
    gcloud container clusters update sandbox --zone="$SANDBOX_ZONE" --node-pool=default-pool \
      --enable-autoscaling --min-nodes=1 --max-nodes="$SANDBOX_MACHINES"
  else
    ask "This creates a second cluster that costs about 6 dollars a day until you run sandbox-off."
    nodes="sandbox-nodes@$PROJECT.iam.gserviceaccount.com"
    if ! gcloud iam service-accounts describe "$nodes" >/dev/null 2>&1; then
      gcloud iam service-accounts create sandbox-nodes
      sleep 10
    fi
    gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$nodes" \
      --role=roles/container.defaultNodeServiceAccount --condition=None >/dev/null
    gcloud artifacts repositories add-iam-policy-binding shop --location="$REGION" \
      --member="serviceAccount:$nodes" --role=roles/artifactregistry.reader >/dev/null
    # Ubuntu, because OpenShell needs Landlock, and Google's own Linux doesn't have it.
    KUBECONFIG=$SANDBOX_KUBE gcloud container clusters create sandbox --zone="$SANDBOX_ZONE" \
      --num-nodes=1 --enable-autoscaling --min-nodes=1 --max-nodes="$SANDBOX_MACHINES" --machine-type=e2-standard-4 --disk-size=30 --image-type=UBUNTU_CONTAINERD \
      --enable-ip-alias --enable-dataplane-v2 --workload-pool="$PROJECT.svc.id.goog" --service-account="$nodes"
  fi

  sandbox-kubectl apply -f https://github.com/kubernetes-sigs/agent-sandbox/releases/download/v1.0.15/sandbox.yaml
  sandbox-kubectl -n agent-sandbox-system rollout status deployment/agent-sandbox-controller --timeout=10m
  # It lets in only programs with a pass from the shop's cluster. And "empty_dir": a locked room gets no disk
  # of its own. We don't need one, and 16 rooms with 2 GB each used up our Google limit.
  helm --kubeconfig "$SANDBOX_KUBE" upgrade --install openshell oci://quay.io/ai-openshell/charts/openshell \
    --version 0.1.14 --namespace openshell --create-namespace \
    --set server.telemetryEnabled=false \
    --set server.oidc.issuer="https://container.googleapis.com/v1/projects/$PROJECT/locations/$REGION/clusters/$CLUSTER" \
    --set-string 'gatewayConfig.openshell\.gateway\.oidc.admin_role=' \
    --set-string 'gatewayConfig.openshell\.gateway\.oidc.user_role=' \
    --set-string 'gatewayConfig.openshell\.drivers\.kubernetes.workspace_volume=empty_dir' \
    --set server.workspaceDefaultStorageSize=1Gi \
    --set resources.requests.cpu=250m --set resources.requests.memory=512Mi \
    --wait --timeout 15m

  gcloud compute addresses describe openshell-ip --region="$REGION" >/dev/null 2>&1 ||
    gcloud compute addresses create openshell-ip --region="$REGION" --subnet=default --addresses=10.128.15.200
  shop_pods=$(gcloud container clusters describe "$CLUSTER" --region="$REGION" --format='value(clusterIpv4Cidr)')
  [ -n "$shop_pods" ] || { echo "I can't find the shop's cluster."; exit 1; }
  sed "s|SHOP_PODS|\"$shop_pods\"|" sandbox/openshell-private.yaml | sandbox-kubectl apply -f -

  # The receipts pods need OpenShell's certificate, to know that it talks to the right one.
  certificate=$(mktemp)
  sandbox-kubectl get secret openshell-client-tls -n openshell -o jsonpath='{.data.ca\.crt}' | base64 -d > "$certificate"
  kubectl create configmap openshell-ca --from-file=ca.crt="$certificate" --dry-run=client -o yaml | kubectl apply -f -
  rm "$certificate"

  echo "Waiting for the private address..."
  sandbox-kubectl wait service/openshell-private -n openshell --timeout=5m \
    --for=jsonpath='{.status.loadBalancer.ingress[0].ip}'=10.128.15.200
  echo "The locked rooms are ready."
}

## sandbox-off: delete the cluster with the locked rooms, to save money. Receipts wait or fail until sandbox-on
sandbox-off() {
  ask "This deletes the cluster 'sandbox'. ./cloud.sh sandbox-on creates it again."
  sandbox-kubectl delete service openshell-private -n openshell --ignore-not-found --timeout=5m || true
  gcloud container clusters delete sandbox --zone="$SANDBOX_ZONE" --quiet
}

sandbox-kubectl() { KUBECONFIG=$SANDBOX_KUBE kubectl "$@"; }

# ---------- Runs the command you typed ----------

command=${1:-help}
if grep -q "^## $command:" "$0"; then
  # Always use our project, even if gcloud is set to another one.
  export CLOUDSDK_CORE_PROJECT=$PROJECT
  # And always the shop's cluster, even in a tab where kubectl talks to the other one.
  export KUBECONFIG=$HOME/.kube/config
  shift
  "$command" "$@"
else
  [ "$command" = help ] || echo "There is no command called '$command'."
  echo "Use: ./cloud.sh COMMAND"; echo
  grep '^## ' "$0" | sed 's/^## /  /'
fi
