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

## Enable open-source security gates (optional)

Install the scanners you want under the worker account, then list them in
`BRIDGE_SECURITY_CHECKS`. They run after the base QA suite on the same pinned
revision. An enabled scanner that is not installed fails the run instead of
being skipped.

| Check | Tool | What it catches |
|---|---|---|
| `secret_scan` | [gitleaks](https://github.com/gitleaks/gitleaks) 8.19+ | Committed keys, tokens and passwords |
| `sast` | [Semgrep](https://github.com/semgrep/semgrep) | Risky code patterns (OWASP Top 10 and more) |
| `dependency_audit` | [OSV-Scanner](https://github.com/google/osv-scanner) | Known-vulnerable dependencies |
| `dast_baseline` | [OWASP ZAP](https://www.zaproxy.org/docs/docker/baseline-scan/) baseline via Docker | Passive scan of your **own** staging site |

```powershell
$env:BRIDGE_SECURITY_CHECKS = "secret_scan,sast,dependency_audit"
# Optional: local rules instead of the Semgrep registry default (p/default)
$env:BRIDGE_SEMGREP_CONFIG = "C:\QA\semgrep-rules.yml"
# dast_baseline only: your staging URL. Warnings fail the gate unless you set
# BRIDGE_ZAP_IGNORE_WARNINGS=1. It scans the deployed staging site, not the candidate commit.
$env:BRIDGE_ZAP_TARGET = "https://staging.example.com"
```

To make a gate mandatory, set `QUALITY_REQUIRED_CHECKS` on the VM to the same
names. Automated QA then fails if a worker did not run them.

## Enable MCP tools for audits (optional)

The **Audit & complete** workflow's code and UI auditors can use MCP tools,
for example Playwright MCP to click through your staging UI and GitHub MCP
for read-only repository, issue and pull request context. Tools are off
unless you configure them here; a work packet can never enable them, and
roles that edit files never receive them.

1. Copy `bridge/mcp/mcp-config.example.json` to a folder **outside** the
   target checkout, such as `C:\QA\mcp-config.json`. Set
   `--allowed-origins` to your staging origin. For GitHub, set
   `GITHUB_READONLY_TOKEN` to a fine-grained, read-only token.
2. Allow exact tool names only. Leave out tools that type, upload files or run
   scripts unless you need them.

```powershell
$env:BRIDGE_MCP_CONFIG = "C:\QA\mcp-config.json"
$env:BRIDGE_MCP_TOOLS = "mcp__playwright__browser_navigate,mcp__playwright__browser_snapshot,mcp__playwright__browser_click,mcp__playwright__browser_take_screenshot,mcp__playwright__browser_console_messages,mcp__playwright__browser_network_requests,mcp__github__get_file_contents,mcp__github__search_code,mcp__github__list_issues,mcp__github__list_pull_requests"
# Roles allowed to use them (default: code_auditor,ui_auditor; writing roles are rejected)
$env:BRIDGE_MCP_PHASES = "code_auditor,ui_auditor"
# The page the UI auditor starts from
$env:BRIDGE_UI_AUDIT_URL = "https://staging.example.com"
```

Mission Control's worker panel shows which security gates and MCP servers each
worker reports. Point both tools at staging, never production.
