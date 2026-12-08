#!/usr/bin/env bash
set -euo pipefail

# Interactive, no-echo configuration for a dev VM. The key never appears in
# shell history, process arguments, logs, or this repository.
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
env_file="${1:-$root/.env}"

if [[ ! -f "$env_file" ]]; then
  echo "Missing environment file: $env_file" >&2
  exit 2
fi

read -r -s -p "Paste the NEW rotated OpenRouter key: " provider_key
echo
if [[ ! "$provider_key" =~ ^sk-or-v1-[A-Za-z0-9_-]{20,}$ ]]; then
  echo "The value does not look like an OpenRouter key." >&2
  unset provider_key
  exit 2
fi

tmp="$(mktemp "${env_file}.XXXXXX")"
trap 'rm -f "$tmp"; unset provider_key' EXIT
chmod 600 "$tmp"
awk '!/^OPENROUTER_(ENABLED|API_KEY|MODEL)=/' "$env_file" > "$tmp"
{
  printf 'OPENROUTER_ENABLED=true\n'
  printf 'OPENROUTER_API_KEY=%s\n' "$provider_key"
  printf 'OPENROUTER_MODEL=openrouter/auto\n'
} >> "$tmp"
unset provider_key
chmod --reference="$env_file" "$tmp" 2>/dev/null || chmod 600 "$tmp"
mv "$tmp" "$env_file"
trap - EXIT
echo "OpenRouter configured in $env_file. Restart the agent to activate it."
