# Production operations for the AI agent

This deployment runs Mission Control and the agent API only. CloudOps remains a separate Git-managed target. This profile is a single control-plane VM with SQLite, not a high-availability cluster.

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
DATABASE_URL=postgresql+psycopg://agent:<password>@<private-cloud-sql-address>/agent
```

`viewer` can read reports, `operator` can run workflows and request staging releases, and `release_manager` can also request or cancel production releases if separately enabled. Keep the runner key distinct from the bridge and operator keys. The legacy shared operator key stops working once named entries are configured. Mission Control remembers keys for the current browser tab. Remove or replace a digest and reload the agent to revoke access. This is individual key access over IAP, not federated SSO. Keep company workflow roles (CEO, QA, etc.) distinct from operator access roles.

Grant the VM workload identity access only to the agent-owned Secret Manager
namespace. Do not mount service-account keys. Production startup rejects the
local JSON secret backend.

Use private-IP managed PostgreSQL with automated backups and point-in-time
recovery. Production startup rejects SQLite because a single local database
cannot provide the required availability or recovery guarantees.

For a new VM, export `BRIDGE_TOKEN` and `AGENT_OPERATOR_KEYS` and run the [VM deployment](README.md) from the reviewed Git checkout. On an existing VM, the deploy script preserves `/etc/cloudops/env`; update the profile there and reload the service. In production the service mounts only the target folder read-only; publication happens on the Windows worker. Keep the agent and console ports on loopback. Provision Git access for the Windows task and protect the product's default and release branches.

## Backups and recovery

The snapshot is a consistent SQLite copy, including committed WAL data. It does not capture checkout files, VM configuration, secrets, or the Windows credential store. Track the deployed commit and protect configuration and credentials separately.

```bash
sudo install -m 644 /opt/cloudops/deploy/vm/systemd/cloudops-agent-backup.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cloudops-agent-backup.timer
sudo systemctl start cloudops-agent-backup.service
sudo journalctl -u cloudops-agent-backup.service -n 20
```

The timer retains 14 daily verified local snapshots in `/app/data/backups`. That volume is lost if the VM disk is lost. To enable off-host copies, install `gcloud` on the VM and set `AGENT_BACKUP_GCS_URI=gs://YOUR_PRIVATE_BACKUP_BUCKET/agent` in `/etc/cloudops/backup.env`. Give the VM's backup identity object-create permission on that bucket, configure lifecycle retention, and give restore access to a separate operator identity. The upload is create-only and the timer reports an upload failure without deleting the local snapshot. Verify a download and restore from the bucket before relying on it. Do not copy the live `agent.db` file directly.

To rehearse without touching the live DB, run from `/opt/cloudops/agent` with a snapshot name from the backup log:

```bash
sudo docker compose --env-file /etc/cloudops/env exec -T agent \
  python -m app.backup restore /app/data/backups/agent-SNAPSHOT.db /app/data/restore-check.db
```

The tool refuses to overwrite a file. It clears old worker leases and interrupts unfinished release requests so they cannot replay after a restore. For incident recovery, first stop Windows workers and release runners. Restore to a new file, set `DATABASE_URL=sqlite:////app/data/<restored-file>` and temporarily set `ENABLE_SCHEDULER=false` in `/etc/cloudops/env`, then reload. Inspect queued jobs, Git candidates, and actual Cloud Run state before reconnecting workers, enabling the scheduler, or issuing another release. Keep the original database until recovery is confirmed.

## Monitor and validate the rollout

- Check `http://127.0.0.1:8080/ready` on the VM. It checks the DB and recent successful scheduler/watchdog ticks. Worker connectivity is separate: an offline worker must not make Mission Control unavailable.
- In **Quality & operations → Production diagnostics**, look for scheduler failures, disconnected or QA-incapable workers, expired leases, blocked Autopilot runs, disk pressure, and releases needing reconciliation.
- Forward the agent container logs and backup systemd unit logs to your logging system. Route `agent_production_degraded` and failed backup runs to on-call; monitor for absence of the periodic `agent_production_healthy` / `agent_production_degraded` messages to catch VM or process loss. Retain `operator_action` entries for review. These log signals are available in the agent; cloud log forwarding and notification destinations require VM configuration.
- Authenticate a read-only key, a write key, and the Windows worker. Run one real candidate through Claude Code, Git publication, pinned QA, and QC. Interrupt it once and confirm it resumes with a new lease.
- If using Windows `-AtStartup`, reboot without logging in and verify the worker actually runs a Claude Code task and a Chromium QA job. The presence of a heartbeat alone does not prove that the Claude Code login survived.
- Separately, verify staging Cloud Run `stage` and an operator-requested promotion with the trusted host runner if release operations are in scope. Production traffic is never moved by Autopilot.
