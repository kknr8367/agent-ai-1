# Quality & Operations runbook

The GCP Linux VM hosts the control plane. Windows connects through the existing IAP SSH tunnel and runs Claude Code and, when enabled, the automation suite. Open `http://127.0.0.1:3100/operations` through the tunnel after entering the operator token in Mission Control.

## Website verification

1. **Manual:** Open the staging site at the exact deployed commit. Walk the checklist items in a real browser: desktop/mobile navigation, keyboard focus, form errors, authorized onboarding, and staging recovery. Record each outcome and its observed evidence against the full Git SHA. A manual record is operator evidence, not an AI verdict.
2. **Automated:** Push the intended version to the configured delivery branch. Configure the external target suite on the dedicated Windows worker as described in `bridge/windows/README.md`. Queue the full commit SHA. The worker checks branch ancestry, runs the configured suite in an isolated worktree, and reports the measured exit code. A failed or unexecuted suite cannot count as a pass.
3. **Load:** Set `OPS_STAGING_HEALTH_URL` to one authorized staging health path reachable **from the agent container** (`/health`, `/ready`, or `/api/health/ready`). Use a private staging service or an authorized internal readiness proxy. Do not configure production or a third-party site. The API does not accept a URL, method, headers or load parameters from the browser. The predefined profiles send at most 96 GET requests at up to eight starts per second, with four workers and a 25-second overall timeout. The p95 is sampled successful response-header latency, not a production capacity estimate.
4. **Defensive repair:** Queue a Mission Control goal with findings from the owned product and choose **Defensive repair & verification**. The reviewer produces remediation evidence, the file-editing role applies the scoped fix, and the same Windows verification suite tests the resulting revision. No intrusive probes or exploit attempts are part of this flow.

## Storage and market watch

- The console shows free space on the agent data volume. Above `OPS_DISK_WATERMARK` (default 85%), the watchdog deletes only expired regular `load-*.tmp` or `report-*.tmp` files in `DATA_DIR/ops-scratch`; age is at least 24 hours. Use this directory only for disposable automation artifacts. The UI can preview candidates and request cleanup above the watermark. The guard does not touch databases, Git, images, volumes, system files, or Windows storage. Compose caps each service’s Docker logs at three 10 MB files; size database and Docker volumes separately.
- Every hour the scheduler checks whether another product research review is due (default every seven days per active product; `UPGRADE_RESEARCH_DAYS=0` disables it). Research → Agent Adopter → Upgrade Planner yields a sourced candidate with permissions, license, tests and rollback. It does not execute content from the web, install a new backend, or modify live code. To implement a candidate, submit it to Product Delivery with acceptance checks.

## Autopilot and recovery

- Enable a maintenance objective under **Autopilot & recovery**, choosing **Maintenance** (one verified candidate per cycle) or **Security & completeness audit** (a code and UI audit, a risk-ranked gap plan, a fix, new tests, and revision-pinned verification — repeating up to five rounds per cycle while the planner reports gaps remaining). Each cycle measures the configured Windows suite — and any enabled security gates — on that commit before QC and rollout planning use it.
- A measured candidate failure can send the work back for repair. After three failed steps, Autopilot blocks that run. It also blocks a QA result with no usable evidence rather than treating it as a product defect. Review the run and use **Retry** after fixing the reported blocker.
- The watchdog defaults to a 45-minute work lease and two requeues on expiration (`BRIDGE_PACKET_LEASE_MINUTES`, `BRIDGE_PACKET_RECOVERIES`). A recovered packet receives a new lease; results from the old lease are rejected. After exhaustion, the goal in Mission Control shows the failure. Worker and QA availability reflect recent heartbeats and installed tools, not a guarantee of Claude Code login or test success.
- With both `AUTO_DEPLOY_STAGING=true` and `agent/policies/safety.yaml`'s `deploy.staging_allowed_without_approval: true` set, a fully verified cycle queues its own staging release — no click needed. Either switch alone leaves staging on the manual path below.

## Manual release from the UI

Configure `OPS_RELEASE_RUNNER_TOKEN` in the agent environment and separately in the host runner’s shell, distinct from the browser and Windows bridge tokens. The runner is not proxied through the browser. Keep Google Cloud credentials and release config on the VM host. Provision IAM and Cloud Run resources separately, using the target repository's release configuration.

1. Use **Quality & operations → Manual Cloud Run release** to select the environment, no-traffic deploy or promotion, and the reviewed SHA.
2. On the Linux VM, from a checkout containing the trusted runner, either execute one request:

   ```bash
   python3 deploy/cloudrun/run-request.py --id 123 \
     --checkout /path/to/reviewed/checkout \
     --config /etc/cloudops/release.json --project YOUR_PROJECT
   ```

   or run the runner continuously so it executes every release as soon as it reaches `queued` (recommended if automatic staging deploys or the production rollout policy below are in use):

   ```bash
   python3 deploy/cloudrun/run-request.py --poll --allow-prod \
     --checkout /path/to/reviewed/checkout \
     --config /etc/cloudops/release.json --project YOUR_PROJECT
   ```

   `--allow-prod` does not bypass approval — a production release only ever reaches `queued` after a release manager has already clicked Approve, so running the poller with that flag set is the normal steady-state configuration, not a safety trade-off.

3. The host runner checks `HEAD` against the request, archives that immutable revision, and invokes the reviewed target checkout’s `deploy/cloudrun/deploy.sh`. It never pulls, changes branches, or runs a command from a browser text field. Production requires both `OPS_ALLOW_PROD_RELEASES=true` on the agent and `--allow-prod` for that host invocation, and the request must first be approved under **Approvals**: a release manager other than the requester for a manually requested production release, or any release manager for one the agent auto-prepared under the rollout policy below (it has no human requester to distinguish from). If the runner stopped mid-operation, reconcile actual Cloud Run traffic first, then use `--id 123 --interrupt` from the same runner account to close the record before retrying.

## Production rollout policy (optional, opt-in)

A release manager can set a standing policy under **Quality & operations → Production rollout policy**: list protected paths (e.g. `auth/`, `billing/`, `payments/`, `iam/`, `deploy/`) that must always stay fully manual. By default (**Require a passing staging deploy first** stays on), eligibility only applies after a policy-eligible staging deploy (see above) succeeds. If you have no staging environment, a release manager can explicitly turn that requirement off; eligibility is then judged directly once a scheduled cycle finishes with all tests and configured security gates passing on the exact commit — with no staging step in between. Either way, when a change is eligible and touches none of the protected paths, the agent automatically prepares a production request with the evidence attached — tests, security gates (and the staging deploy, if required) all passing, plus the exact changed files. **A release manager must still click Approve once** in Approvals before it executes; because the request has no human requester to distinguish from, any release manager may click it, not specifically a different one. Any change that is ineligible — because it touches a protected path, a check failed, or the policy is off — stays on the fully manual request path above. Enabling the policy requires at least one protected path; an empty list cannot be saved as enabled.

If you have no staging environment and want one, `deploy/cloudrun/deploy.sh.example` is an untested starting-point template implementing a single-project, no-traffic-revision-then-promote pattern — each release deploys as a new Cloud Run revision of the same service with no traffic first, so it can be smoke-tested at its own URL before any real user sees it. Copy it into your application's own repository as `deploy/cloudrun/deploy.sh` and adapt the build step to your actual Dockerfile before relying on it; it has not been run against a real GCP project.
