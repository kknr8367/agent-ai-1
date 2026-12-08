# CloudOps AI Company

This project develops the AI agent and its Mission Control console. CloudOps is the target application the agent develops and verifies through Git, not a component of the agent runtime. The GCP Linux VM hosts Mission Control and the agent API; the Windows bridge runs the local Claude Code CLI with its existing login. The VM does not use an Anthropic API key.

For interactive research, use the [Evidence workbench](WORKBENCH.md): connect model accounts, browse or supply GitHub repositories, read a public page, and generate a downloadable answer with sources. It does not need the bridge or a global OpenRouter key.

## Run on a GCP Linux VM

For a team deployment, follow the [production runbook](deploy/vm/PRODUCTION.md) for named access, Supabase Postgres, BigQuery audit delivery, GCS archives, diagnostics, and live rollout checks. The steps below also support local SQLite development with a shared token.

1. Use a Git checkout with Docker and the Compose v2 plugin. Copy `.env.example` to `.env`, set distinct `API_TOKEN` and `BRIDGE_TOKEN` values, and configure the delivery branch shared with the Windows clone.
2. On the VM, optionally set `AGENT_WORKSPACE_HOST` in `.env` to the external target checkout. Run `./scripts/start-production.sh` to start the agent API and Mission Control on loopback. It never starts the target.
3. Keep the Windows agent checkout and target Git checkout separate. Set `BRIDGE_WORKSPACE` to the target directory and set `BRIDGE_TOKEN` under the dedicated worker user. Follow the [Windows setup](bridge/windows/README.md) for IAP startup and target QA.
4. Open [Mission Control](http://127.0.0.1:3100), enter the operator credential, and register the CloudOps checkout under **Product registry**. The first registration seeds goals. Mission Control shows live agent health, role activity, in-flight work, and reports. Open **Blockers & fixes** to review failed evidence, follow suggested next steps, and retry a goal. The agent API on port `8080` links to Mission Control; no separate operator login is needed there.

## Workflows and evidence

### Automatic security audits and continuous delivery

Enable Autopilot per product (`/autopilot`) in one of two modes: **Maintenance** (small verified improvements on a cadence) or **Security &amp; completeness audit** (code audit → UI audit → risk-ranked gap plan → fix → tests → revision-pinned QA and configured security gates → review, repeating up to five rounds per cycle while gaps remain). Both run unattended once enabled; nothing else needs to be chosen per cycle.

### Automatic staging deploys and a one-click production gate

A company goal that finishes fully verified (tests and any configured security gates passing on the exact published revision) can deploy itself to staging with no approval click, if **both** `AUTO_DEPLOY_STAGING=true` on the agent **and** `deploy.staging_allowed_without_approval: true` in `agent/policies/safety.yaml` are set — two independent, deliberate opt-ins.

Production stays gated, but a release manager can set a rollout **policy** once under Quality & operations → Production rollout policy: list protected paths (e.g. `auth/`, `billing/`, `iam/`) that must always stay fully manual. By default a release must first deploy cleanly to staging; if you have no staging environment, a release manager can explicitly turn that requirement off so eligibility is judged directly from the verified commit (tests and security gates passing on the exact revision) instead. Either way, when a policy-eligible change touches none of those protected paths, the agent automatically prepares a production request and evidence — but **a release manager must still click Approve once** in Approvals. The agent never clicks that approval itself, and any change touching a protected path, or any change when the policy is off, always needs a fully manual request. A continuously-running release runner (`deploy/cloudrun/run-request.py --poll`) then executes whatever has reached the `queued` state — all required gating, including that one click for production, has already happened by the time a release reaches that state. `deploy/cloudrun/deploy.sh.example` is an untested starting-point template for a single-project, no-traffic-revision-then-promote deploy pattern if you don't already have one.

### Human approvals

The agent never guesses at decisions it is not authorized to make. When a role needs a credential, an IAM or permission change, a production action, a destructive step, or spend beyond the daily cap, it stops and raises a request in [Approvals](http://127.0.0.1:3100/approvals). The goal waits in `awaiting_approval`. Approving resumes the same step with your decision and note in its prompt; rejecting blocks the goal so you can retry it from **Blockers & fixes**. Secrets, IAM, production releases, dangerous commands and spend overrides require a `release_manager`, and a production release must be approved by a different release manager than the one who requested it. A secret entered during approval is stored server-side and never returned by the API or written to logs.

### OpenRouter reasoning

OpenRouter is an optional server-side reasoning layer for planning and report
roles. A single key can route among Claude, OpenAI, Gemini, and other models;
the restricted Claude Code bridge remains responsible for file edits and
repository verification. Model keys are never Mission Control login tokens and
are never stored in the browser.

On a dev VM, rotate any exposed key and configure the replacement without echo
or shell-history leakage:

```bash
./scripts/configure-openrouter.sh
docker compose --env-file .env -f agent/docker-compose.yml up -d --build
```

Then open **AI agents → Model providers** and run the bounded connectivity test.
For production, use `OPENROUTER_SECRET_NAME` with GCP Secret Manager instead of
placing the key in an environment file.

- **Product delivery:** assess the current code, implement one slice, run QA against the build’s Git revision, then generate release-review and rollout documentation.
- **Audit & complete (code + UI):** a code auditor and a UI auditor inspect the product (the UI auditor can click through staging with an allowlisted Playwright MCP browser), a gap planner ranks gaps by risk and picks one slice, a developer builds it, a test engineer adds tests, automated QA plus any configured security gates verify the exact commit, and QC reviews it. Optionally it starts another round while gaps remain, up to five rounds. With `LANGGRAPH_ENABLED=true` and OpenRouter configured, the gap planner runs as a two-step LangGraph graph (gap register, then slice selection).
- **Executive and SOC:** assess product priorities with the CEO and engineering manager workflow, or queue read-only defensive triage and evidence review.
- **Client onboarding:** create provider-specific steps and prerequisite checks; does not provision customer access.
- **Sales and research:** use the growth workspace to queue product messaging and LinkedIn drafts. Evaluate and register tools or agent candidates separately. These workflows do not publish posts, install researched tools or silently switch model backends.

POWER mode advances multiple goals without waiting for one goal to finish. Windows workers use separate Git worktrees. Reports and QA do not publish changes; the worker serializes writes to the delivery branch and only publishes successful executions. `done` means the workflow produced its intended outputs, not that a live release or external action took place.

Open [Autopilot & recovery](http://127.0.0.1:3100/autopilot) to set one maintenance objective and a per-product cadence. With a QA-enabled worker available, the agent plans one change, writes a candidate to `autodev/`, tests that exact commit, and produces QC and rollout reports. Measured failures can return to the developer role; repeated failures or exhausted worker leases block the run and preserve the evidence for retry. Pausing stops new cycles. This workflow does not adopt external tools, deploy or promote releases, or send external communications.

Open [Quality & Operations](http://127.0.0.1:3100/operations) for manual website evidence, revision-pinned automated verification, bounded staging performance checks, storage preview, and manual Cloud Run requests. The [operations runbook](deploy/vm/QUALITY-OPERATIONS.md) covers VM configuration, Windows test prerequisites, defensive repair, and scheduled market research.

## Target application

The agent can use the [CloudOps product requirements](agent/missions/cloudops-platform/PRD.md) as input. CloudOps source and deployment manifests belong in a separate target repository. The agent-side `deploy/cloudrun/run-request.py` accepts that external checkout when running a queued release.

Verify locally with `python -m pytest agent/tests`. After `npm ci && npm run build` in `company-console`, run `python scripts/smoke-ui.py` to exercise the agent UI against a local API. For Chromium interaction tests, install Chromium with `npx playwright install chromium` from `company-console`, then run `python scripts/smoke-ui.py --browser` from the root.
