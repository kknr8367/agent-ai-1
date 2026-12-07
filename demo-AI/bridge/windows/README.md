# Windows Server ↔ GCP Linux VM (Claude Code bridge)

| Role | OS | Component |
|------|-----|-----------|
| Orchestrator | **GCP Linux VM** | `agent/` Docker + systemd |
| Brain | **Windows Server** | Claude Code CLI + this bridge |

The VM does not need an Anthropic API key. The worker uses Claude Code's existing login in a dedicated non-admin Windows account.

## One-time setup (Windows Server)

1. Install **Python 3.12+**, **Git**, **Claude Code CLI 2.1.248 or newer** (for [restricted report and defensive-edit modes](https://code.claude.com/docs/en/cli-reference)), and **Google Cloud SDK**.
2. Clone this agent repository and the target product repository separately. Set `$env:BRIDGE_WORKSPACE = "C:\Work\CloudOps"` to the target checkout (or its scoped product directory). Give the worker write access to the target’s `autodev/` candidate branch, protect the default/release branches, and seed the candidate branch from a reviewed commit.
3. Sign in to Claude Code and gcloud as the same Windows account. Run `gcloud compute ssh cloudops-agent --zone us-central1-a --tunnel-through-iap` once interactively to provision the SSH key and verify the host key. The identity needs IAP and OS Login access to the VM; enable Linux SSH local forwarding. Only TCP 22 is needed from IAP.
4. Start the agent-only tunnel and worker together:

```powershell
$env:BRIDGE_TOKEN = "<same as VM /etc/cloudops/env>"
.\Start-All.ps1 -Instance cloudops-agent -Zone us-central1-a -Project YOUR_PROJECT
```

Or install the scheduled task under the same Windows account. If enabling QA, set it up below before installing the task.

```powershell
$env:AGENT_URL = "http://127.0.0.1:8080"
$env:BRIDGE_TOKEN = "<same as VM /etc/cloudops/env>"
.\Install-BridgeService.ps1 -Instance cloudops-agent -Zone us-central1-a -Project YOUR_PROJECT
```

The task runs at user logon, restarts on failure, and needs that user to stay signed in. It starts its own IAP tunnel when `-Instance` is supplied. Configuration and the DPAPI-encrypted token are in `%LOCALAPPDATA%\CloudOps\CloudOpsClaudeBridge`, alongside the logs. Rotate any token previously stored in a legacy `bridge.env.ps1`.

For a boot-time task, add `-AtStartup` to the same command after signing in to Claude Code and gcloud as the dedicated worker user. Windows Task Scheduler stores the account credential entered at the prompt. The account must have **Log on as a batch job** on that server; grant that right through the host's normal policy if needed. Install under the account it will run as so it uses the same profile and encrypted token. Test a reboot without interactive logon, followed by a real Claude Code and QA task; Windows policy and credential providers can affect unattended sign-in.

## Manual run with an existing tunnel

```powershell
# Separate shell:
.\Start-IapTunnel.ps1 -Instance cloudops-agent -Zone us-central1-a -NoProduct
# Worker shell:
$env:AGENT_URL = "http://127.0.0.1:8080"
$env:BRIDGE_TOKEN = "…"
.\Start-Bridge.ps1 -KeepAwake
```

## Local UI over the tunnel
`-NoProduct` forwards the agent and Mission Control. Use `-AgentOnly` for API forwarding only.

| URL | Purpose |
|-----|---------|
| http://127.0.0.1:3100 | AI Company Console — ingest product, POWER burst, clients, agents |
| http://127.0.0.1:8080 | Agent API and health |

Enter the VM `API_TOKEN` under **Operator access** in Mission Control. The
`BRIDGE_TOKEN` is for the Windows service only. Restart the Windows process after
upgrading it: older bridge versions cannot claim the new company work packets.

The bridge checks out each packet into a temporary detached worktree using the
Windows clone's `origin`. A developer's local changes stay untouched. Parallel
report/QA jobs use isolated worktrees; only one write can publish at a time per
bridge process. Run one write-enabled bridge per delivery branch to avoid push
conflicts. Use a dedicated Windows user without customer production credentials.

## Enable revision-pinned QA

Install the target suite’s dependencies under the worker account. Place a trusted Python runner outside the target checkout; the worker invokes it with the pinned target worktree as its working directory. Have it exit nonzero if required tests did not pass.

```powershell
$env:BRIDGE_QA_PYTHON = "C:\QA\venv\Scripts\python.exe"
$env:BRIDGE_TARGET_QA_SCRIPT = "C:\QA\verify-cloudops.py"
$env:BRIDGE_QA_ENABLED = "1"
```

Set those environment variables for the worker and restart it, or re-register the scheduled task to capture the new configuration. Older monorepo targets can still use their original harness without `BRIDGE_TARGET_QA_SCRIPT`. The suite executes code from the configured delivery
branch, so use a non-admin worker with a dedicated clone and no personal or
production credential stores. Do not point the workspace at an entire user profile.
Queue a published commit SHA from `http://127.0.0.1:3100/operations`, or configure continuous maintenance at `http://127.0.0.1:3100/autopilot`.
