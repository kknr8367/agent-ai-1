#!/usr/bin/env bash
# Deploy / refresh CloudOps agent on a GCE VM (or any SSH host).
# Usage:
#   ./deploy/vm/deploy.sh user@HOST
#   ./deploy/vm/deploy.sh --iap INSTANCE_NAME --zone ZONE
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
MODE="ssh"
TARGET=""
ZONE="${ZONE:-us-central1-a}"
REMOTE_DIR=/opt/cloudops

usage() {
  cat <<EOF
Usage:
  $0 user@host                 # plain SSH
  $0 --iap INSTANCE --zone Z   # gcloud IAP SSH
  $0 --terraform               # terraform apply in deploy/vm/terraform

Env:
  BRIDGE_TOKEN, AGENT_OPERATOR_KEYS (required for initial production config)
  GIT_REMOTE_URL (recommended — laptop Claude Code pushes here)
  GIT_BRANCH (default autodev/cloudops)
  GCP_PROJECT_ID (optional for IAP)
  Deploys committed HEAD. An existing /etc/cloudops/env is preserved.
EOF
}

if [[ $# -lt 1 ]]; then usage; exit 1; fi

case "$1" in
  --terraform)
    cd "$ROOT/deploy/vm/terraform"
    terraform init
    terraform apply
    exit 0
    ;;
  --iap)
    MODE="iap"
    TARGET="${2:?instance name}"
    ZONE="${4:-$ZONE}"
    if [[ "${3:-}" == "--zone" ]]; then ZONE="$4"; fi
    shift 2 || true
    ;;
  -h|--help) usage; exit 0 ;;
  *) TARGET="$1" ;;
esac

: "${BRIDGE_TOKEN:?Set BRIDGE_TOKEN}"
: "${AGENT_OPERATOR_KEYS:?Set AGENT_OPERATOR_KEYS (see the VM production runbook)}"
if [[ ! "$BRIDGE_TOKEN" =~ ^[a-zA-Z0-9_-]{32,}$ || "$BRIDGE_TOKEN" == *change-me* ]]; then
  echo "Use a random URL-safe BRIDGE_TOKEN of at least 32 characters." >&2
  exit 1
fi
keys="$(python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin), separators=(",",":")))' <<<"$AGENT_OPERATOR_KEYS")"
if [[ "$keys" == *"'"* ]]; then
  echo "Invalid character in AGENT_OPERATOR_KEYS." >&2
  exit 1
fi
GIT_REMOTE_URL="${GIT_REMOTE_URL:-}"
GIT_BRANCH="${GIT_BRANCH:-autodev/cloudops}"
project_args=()
if [[ -n "${GCP_PROJECT_ID:-}" ]]; then project_args=(--project "$GCP_PROJECT_ID"); fi

umask 077
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# Deploy a reviewable revision; never upload untracked local credentials or caches.
git -C "$ROOT" archive --format=tar.gz --output="$TMP/cloudops.tgz" HEAD

cat > "$TMP/env" <<EOF
BRIDGE_TOKEN=$BRIDGE_TOKEN
AGENT_PRODUCTION_MODE=true
AGENT_OPERATOR_KEYS='$keys'
EXECUTOR_MODE=claude_code_local
DISABLE_ANTHROPIC_API=true
UNATTENDED_MODE=true
AUTO_APPROVE=true
AUTO_DEPLOY_STAGING=false
AUTO_DEPLOY_PRODUCTION=false
ENABLE_SCHEDULER=true
MISSION_TICK_SECONDS=30
DAILY_SPEND_CAP_USD=100
PAUSE_WHEN_BRIDGE_OFFLINE=true
GCP_PROJECT_ID=${GCP_PROJECT_ID:-}
GCP_REGION=${GCP_REGION:-us-central1}
GIT_REMOTE_URL=$GIT_REMOTE_URL
GIT_BRANCH=$GIT_BRANCH
GIT_AUTO_COMMIT=true
GIT_AUTO_PUSH=true
EOF

remote() {
  if [[ "$MODE" == "iap" ]]; then
    gcloud compute ssh "$TARGET" --zone "$ZONE" "${project_args[@]}" --tunnel-through-iap --command "$*"
  else
    ssh "$TARGET" "$@"
  fi
}

remote_copy() {
  local src="$1" dest="$2"
  if [[ "$MODE" == "iap" ]]; then
    gcloud compute scp --zone "$ZONE" "${project_args[@]}" --tunnel-through-iap "$src" "$TARGET:$dest"
  else
    scp "$src" "$TARGET:$dest"
  fi
}

echo "==> Preparing remote directories"
remote "sudo mkdir -p $REMOTE_DIR /etc/cloudops"
remote_tmp="$(remote 'mktemp -d /tmp/cloudops-agent.XXXXXXXX')"
if [[ ! "$remote_tmp" =~ ^/tmp/cloudops-agent\.[A-Za-z0-9]+$ ]]; then
  echo "Could not verify the remote staging directory." >&2
  exit 1
fi
cleanup() {
  remote "rm -f -- '$remote_tmp/cloudops.tgz' '$remote_tmp/env'; rmdir -- '$remote_tmp'" || true
  rm -rf "$TMP"
}
trap cleanup EXIT

echo "==> Uploading bundle"
remote_copy "$TMP/cloudops.tgz" "$remote_tmp/cloudops.tgz"
remote_copy "$TMP/env" "$remote_tmp/env"

echo "==> Extracting and starting"
remote "(if ! sudo test -e /etc/cloudops/env; then sudo install -m 600 '$remote_tmp/env' /etc/cloudops/env; \
  else echo 'Retaining /etc/cloudops/env; enable production profile there if upgrading.'; fi) && \
  sudo tar --no-same-owner -xzf '$remote_tmp/cloudops.tgz' -C $REMOTE_DIR && \
  sudo cp $REMOTE_DIR/deploy/vm/systemd/cloudops-agent.service /etc/systemd/system/cloudops-agent.service && \
  sudo systemctl daemon-reload && \
  sudo systemctl enable --now docker && \
  sudo systemctl enable cloudops-agent.service && \
  (if sudo systemctl is-active --quiet cloudops-agent.service; then \
    sudo systemctl reload cloudops-agent.service; else sudo systemctl start cloudops-agent.service; fi) && \
  curl --retry 5 --retry-connrefused -fsS http://127.0.0.1:8080/health"

echo "==> Done"
echo "Configure Supabase, BigQuery, and GCS, then perform the restore drill in deploy/vm/PRODUCTION.md."
if [[ "$MODE" == "iap" ]]; then
  echo "On Windows Server: bridge\\windows\\Start-All.ps1 -Instance $TARGET -Zone $ZONE"
fi
