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

- Enable a maintenance objective under **Autopilot & recovery**. Each cycle produces one candidate and measures the configured Windows suite on that commit. QC and rollout planning use the same revision. Autopilot does not run load checks or seek promotion on its own.
- A measured candidate failure can send the work back for repair. After three failed steps, Autopilot blocks that run. It also blocks a QA result with no usable evidence rather than treating it as a product defect. Review the run and use **Retry** after fixing the reported blocker.
- The watchdog defaults to a 45-minute work lease and two requeues on expiration (`BRIDGE_PACKET_LEASE_MINUTES`, `BRIDGE_PACKET_RECOVERIES`). A recovered packet receives a new lease; results from the old lease are rejected. After exhaustion, the goal in Mission Control shows the failure. Worker and QA availability reflect recent heartbeats and installed tools, not a guarantee of Claude Code login or test success.

## Manual release from the UI

Configure `OPS_RELEASE_RUNNER_TOKEN` in the agent environment and separately in the host runner’s shell, distinct from the browser and Windows bridge tokens. The runner is not proxied through the browser. Keep Google Cloud credentials and release config on the VM host. Provision IAM and Cloud Run resources separately, using the target repository's release configuration.

1. Use **Quality & operations → Manual Cloud Run release** to select the environment, no-traffic deploy or promotion, and the reviewed SHA.
2. On the Linux VM, from a checkout containing the trusted runner, execute:

   ```bash
   python3 deploy/cloudrun/run-request.py --id 123 \
     --checkout /path/to/reviewed/checkout \
     --config /etc/cloudops/release.json --project YOUR_PROJECT
   ```

3. The host runner checks `HEAD` against the request, archives that immutable revision, and invokes the reviewed target checkout’s `deploy/cloudrun/deploy.sh`. It never pulls, changes branches, or runs a command from a browser text field. Production requires both `OPS_ALLOW_PROD_RELEASES=true` on the agent and `--allow-prod` for that host invocation. If the runner stopped mid-operation, reconcile actual Cloud Run traffic first, then use `--id 123 --interrupt` from the same runner account to close the record before retrying.
