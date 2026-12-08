# GCP Linux VM agent ↔ Windows Server Claude Code

The VM coordinates product workflows without an Anthropic API key. Cloud Run
promotion is separate from unattended company work.

## Deploy agent
Configure named operator access and recovery using the [production runbook](PRODUCTION.md).
Run from a Git checkout at the reviewed commit. The deploy script uploads the
committed `HEAD`, installs the initial environment only if absent, and starts
the agent and Mission Control as a systemd-managed Compose stack. It does not
start CloudOps. For an existing VM, edit `/etc/cloudops/env` on the VM to change
configuration; an already-running CloudOps stack is left untouched.

Before the first deployment, securely export the production values listed in
the [production runbook](PRODUCTION.md): `BRIDGE_TOKEN`,
`AGENT_OPERATOR_KEYS`, `DATABASE_URL`, `GCP_PROJECT_ID`, and
`GCS_ARCHIVE_BUCKET`. The deploy script rejects an incomplete production
configuration before uploading the release bundle.

The optional Terraform VM bootstrap does not accept secret values as Terraform
variables. Create the complete production environment as a Secret Manager
secret first and set `runtime_env_secret_name` in `terraform.tfvars`; the VM
retrieves it using its workload identity during bootstrap.

```bash
export BRIDGE_TOKEN=$(openssl rand -hex 32)
# Export AGENT_OPERATOR_KEYS, DATABASE_URL, GCP_PROJECT_ID, and
# GCS_ARCHIVE_BUCKET using values from your secret manager.
export GIT_REMOTE_URL=https://github.com/YOUR_ORG/demo-AI.git
export GCP_PROJECT_ID=your-project
./deploy/vm/deploy.sh --iap cloudops-agent --zone us-central1-a
```

To run the AI agent and Mission Control without starting the target application,
use `./scripts/start-production.sh --agent-only` from a Git checkout on the VM.
To index a target repository, set `AGENT_WORKSPACE_HOST` to its separate checkout on the VM.
For QA, load, storage and manual release
flows, see [Quality & Operations](QUALITY-OPERATIONS.md).

## Windows Server (required brain)
See the [Windows runbook](../../bridge/windows/README.md). Run
`Start-All.ps1` to connect by IAP and start the worker, or
`Install-BridgeService.ps1 -Instance cloudops-agent` to run it at user logon.
Mission Control is forwarded to `http://127.0.0.1:3100`.

Agent-only deployment disables the legacy demo mission and upgrade loops. Product
changes are produced by company workflows; Autopilot starts a new candidate only
with a healthy QA-enabled worker. The operator requests releases separately.
