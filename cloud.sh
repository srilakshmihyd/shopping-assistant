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
}

## morning: switch everything on again
morning() {
  db-on || true
  until [ "$(gcloud sql instances describe "$DB" --format='value(state)')" = RUNNABLE ]; do
    echo "Waiting for the database..."; sleep 15
  done
  cluster-connect
  kubectl annotate scaledobject --all autoscaling.keda.sh/paused-replicas-
  kubectl scale deployment website backend --replicas=2
  kubectl scale deployment worker pretend-store redis grafana prometheus --replicas=1
  for part in redis backend website worker pretend-store; do
    kubectl rollout status "deployment/$part" --timeout=10m
  done
  echo "Good morning! Your shop is open."
}

# ---------- Runs the command you typed ----------

command=${1:-help}
if grep -q "^## $command:" "$0"; then
  # Always use our project, even if gcloud is set to another one.
  export CLOUDSDK_CORE_PROJECT=$PROJECT
  shift
  "$command" "$@"
else
  [ "$command" = help ] || echo "There is no command called '$command'."
  echo "Use: ./cloud.sh COMMAND"; echo
  grep '^## ' "$0" | sed 's/^## /  /'
fi
