# Production operations for the AI agent

This deployment runs Mission Control and the agent API only. CloudOps remains a separate Git-managed target. Production state lives in Supabase Postgres; BigQuery receives the durable operator audit stream and Google Cloud Storage receives create-only logical archives.

## Set up named access

Generate a distinct random bridge token with `openssl rand -hex 32`. Generate each operator credential on a trusted terminal; deliver the displayed token to that person through your secret manager. Keep only the JSON entry in the VM configuration.

```bash
python3 - <<'PY'
import hashlib, json, secrets
token = secrets.token_urlsafe(32)
print("Operator credential:", token)
print(json.dumps({"name": "ops@example.org", "role": "operator", "sha256": hashlib.sha256(token.encode()).hexdigest()}))
PY
```

In the root-owned `/etc/cloudops/env` (`chmod 600`), set:

```dotenv
AGENT_PRODUCTION_MODE=true
AGENT_OPERATOR_KEYS='[{"name":"ops@example.org","role":"operator","sha256":"<64 lowercase hex characters>"}]'
GIT_BRANCH=autodev/cloudops
SECRET_BACKEND=gcp
GCP_PROJECT_ID=your-production-project
DATABASE_URL=postgresql+psycopg://postgres.<project-ref>:<password>@<region>.pooler.supabase.com:5432/postgres
DATABASE_POOL_MODE=session
BIGQUERY_ENABLED=true
BIGQUERY_PROJECT_ID=your-production-project
BIGQUERY_DATASET=horizonvigil_agent
BIGQUERY_AUDIT_TABLE=operator_audit
GCS_ARCHIVE_BUCKET=your-private-agent-archive
```

`viewer` can read reports, `operator` can run workflows and request staging releases, and `release_manager` can also request or cancel production releases if separately enabled. Keep the runner key distinct from the bridge and operator keys. The legacy shared operator key stops working once named entries are configured. Mission Control remembers keys for the current browser tab. Remove or replace a digest and reload the agent to revoke access. This is individual key access over IAP, not federated SSO. Keep company workflow roles (CEO, QA, etc.) distinct from operator access roles.

Grant the VM workload identity access only to the agent-owned Secret Manager
namespace. Do not mount service-account keys. Production startup rejects the
local JSON secret backend.

If OpenRouter reasoning is enabled, store the rotated credential under the
`OPENROUTER_SECRET_NAME` secret (default `openrouter-api-key`) and grant only
`secretAccessor` on that one secret. The Mission Control operator credential is
separate and must never be reused as a model-provider key.

Use a Supabase direct connection for migrations and backups, or session-pooler
port 5432 for this persistent VM. Transaction-pooler port 6543 is supported by
setting `DATABASE_POOL_MODE=transaction`, which disables prepared statements as
required by Supavisor. Every application table is schema-qualified under the
private `agent_private` schema; `anon` and `authenticated` receive no schema
access. Never put the database password or a Supabase service-role key in the
browser. Production startup rejects SQLite.

Before startup, replace `YOUR_GCP_PROJECT` in `deploy/gcp/bigquery.sql` and run
it with `bq query --use_legacy_sql=false`. Grant the VM identity only BigQuery
data editor on that dataset and object creator on the archive bucket. Configure
bucket retention, versioning, lifecycle rules, and a separate restore identity.

For a new VM, export `BRIDGE_TOKEN` and `AGENT_OPERATOR_KEYS` and run the [VM deployment](README.md) from the reviewed Git checkout. On an existing VM, the deploy script preserves `/etc/cloudops/env`; update the profile there and reload the service. In production the service mounts only the target folder read-only; publication happens on the Windows worker. Keep the agent and console ports on loopback. Provision Git access for the Windows task and protect the product's default and release branches.

## Archives and recovery

The production scheduler writes a create-only, CRC32C-verified gzip JSONL
logical archive of all control-plane tables to GCS every 24 hours. Supabase's
managed database backups and point-in-time recovery remain the primary database
recovery mechanism; the GCS archive is an independent audit/reconstruction copy.
Test both Supabase PITR and archive download regularly.

For incident recovery, first stop Windows workers and release runners and set
`ENABLE_SCHEDULER=false`. Restore Supabase to a new project or point in time,
validate the `agent_private` schema, then update the server-side connection URL.
Inspect queued jobs, Git candidates, and actual Cloud Run state before enabling
the scheduler or reconnecting workers. The older `app.backup` SQLite command and
VM backup timer remain development/migration utilities only.

## Monitor and validate the rollout

- Check `http://127.0.0.1:8080/ready` on the VM. It checks the DB and recent successful scheduler/watchdog ticks. Worker connectivity is separate: an offline worker must not make Mission Control unavailable.
- In **Quality & operations → Production diagnostics**, look for scheduler failures, disconnected or QA-incapable workers, expired leases, blocked Autopilot runs, disk pressure, and releases needing reconciliation.
- Forward agent logs to your logging system. Route `agent_production_degraded`, BigQuery export failures, and GCS archive failures to on-call; monitor for absence of periodic health messages. BigQuery is the durable operator-action review trail, while the Supabase outbox retains failed deliveries for retry.
- Authenticate a read-only key, a write key, and the Windows worker. Run one real candidate through Claude Code, Git publication, pinned QA, and QC. Interrupt it once and confirm it resumes with a new lease.
- If using Windows `-AtStartup`, reboot without logging in and verify the worker actually runs a Claude Code task and a Chromium QA job. The presence of a heartbeat alone does not prove that the Claude Code login survived.
- Separately, verify staging Cloud Run `stage` and an operator-requested promotion with the trusted host runner if release operations are in scope. Production traffic is never moved by Autopilot.
