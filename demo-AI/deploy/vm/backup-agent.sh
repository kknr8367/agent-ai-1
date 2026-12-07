#!/usr/bin/env bash
# VM-only backup runner: keep a consistent local copy, optionally archive to GCS.
set -euo pipefail
umask 077

destination="${AGENT_BACKUP_GCS_URI:-}"
if [[ -n "$destination" && ! "$destination" =~ ^gs://[a-z0-9][a-z0-9._-]{1,61}[a-z0-9](/[a-zA-Z0-9_-]+)*$ ]]; then
  echo "AGENT_BACKUP_GCS_URI must be a gs://bucket with an optional simple path prefix." >&2
  exit 2
fi

compose=(docker compose --env-file /etc/cloudops/env)
snapshot="$("${compose[@]}" exec -T agent python -m app.backup backup --keep 14)"
if [[ ! "$snapshot" =~ ^/app/data/backups/agent-[0-9]{8}T[0-9]{12}Z\.db$ ]]; then
  echo "Backup command returned an unexpected snapshot path." >&2
  exit 1
fi
echo "Verified agent snapshot: $snapshot"

if [[ -n "$destination" ]]; then
  staging="$(mktemp -d)"
  file="$staging/${snapshot##*/}"
  trap 'rm -f -- "$file"; rmdir -- "$staging"' EXIT
  "${compose[@]}" cp "agent:$snapshot" "$file"
  gcloud storage cp --quiet --if-generation-match=0 "$file" "$destination/${snapshot##*/}"
  echo "Agent snapshot archived off-host."
fi
