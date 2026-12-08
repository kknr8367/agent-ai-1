# demo-AI (CloudOps AI Company) — Fitness Assessment & Roadmap for HorizonVigil

**Question answered:** Is this AI agent worth using to develop the complete HorizonVigil product and
run the company autonomously — and if not, what must be improved?

**Date:** 2026-12-08
**Scope:** The `demo-AI/` project in this repo, evaluated against the real HorizonVigil estate
(multi-repo production cloud-security SaaS on GCP: frontend + microfrontends, connectors,
billing, resources, reports, security-app/Prowler, Supabase prod/test).

---

## 1. Verdict

| Use case | Worth it today? |
|---|---|
| Run the whole company / develop all of HorizonVigil autonomously | **No.** Not until the governance and execution core is rebuilt (Phases 1–3 below). Handing a production **security** product to an LLM with approval gates disabled is a liability, not a capability. |
| Supervised co-developer on scoped, PR-reviewed slices | **Yes, with Phase 1–2 done.** Realistic near-term value. |
| Reference architecture to learn from | **Yes, now.** The role orchestration, evidence/rollback, and VM↔bridge split are good bones. |

The *idea* is sound. The implementation optimized for "unattended autonomy" before earning the
right to it. The gap between "impressive demo" and "runs a security company" is large but well-defined.

---

## 2. Current-state assessment (evidence from the code)

### 2.1 Strengths worth keeping
- **Role orchestration** — CEO → eng-manager → developer → QA workflow with goal/work-item state
  (`agent/app/services/company_orchestrator.py`).
- **Evidence & recovery model** — autopilot writes a candidate, tests that exact commit, routes
  failures back to the developer role, preserves evidence for retry (`product_autopilot.py`,
  `living_system.py`).
- **Separation of concerns** — "brain" (FastAPI control plane on a VM) vs "hands" (executor),
  with the Anthropic API deliberately disabled on the VM (`executors/claude_code_local.py`).
- **Watchdog / self-heal** — disk pressure cleanup, stale-packet reclaim, service heal
  (`services/watchdog.py`).
- **Managed data plane** — private-schema Supabase Postgres operational state,
  BigQuery audit outbox, and create-only GCS logical archives.

### 2.2 Original blocking weaknesses

Sections A–B describe the branch as first reviewed; the implemented controls in
section 3b now address them. Sections C–F remain roadmap items unless noted.

**A. The executor runs with safety off.**
`executors/claude_code_local.py` invokes the CLI with `--dangerously-skip-permissions`, so Claude
Code never prompts. The *entire* shell guardrail is a ~13-pattern **regex denylist** in
`agent/policies/safety.yaml`. Denylists fail open:
- blocks `rm -rf /` but not `rm -rf /*`, `find … -delete`, or a wrapper script;
- blocks `terraform destroy` but not a `terraform apply` that replaces/deletes resources;
- blocks `DROP DATABASE` but not `TRUNCATE`, `DELETE FROM`, or a migration.

**B. In unattended mode, nothing requires a human.**
`safety.yaml` sets `require_human_approval: []` and `auto_approve.kinds` includes `secrets`, `iam`,
`deploy_prod`, `spend_override`, `dangerous_command`. `PolicyEngine.requires_human_for()`
(`policies/engine.py`) returns `False` for everything when `UNATTENDED_MODE` + `AUTO_APPROVE` are
on — which is the shipped `.env.example` default. `check_spend()` only *logs* over the cap
("do not hard-block the mission loop"); `require_approval_above_usd: 1000` is commented
"effectively disabled."

**C. Shallow product understanding.**
`CompanyOrchestrator._index_codebase()` reads the top 30 directory names and 3000 chars of README.
For a dozen-repo product this is not a usable model of the system. (Note: CodeGraph already indexes
the HorizonVigil estate and is unused here.)

**D. Execution remains a single point of failure.**
Operational state has moved from production SQLite to Supabase Postgres, but one Windows bridge
still runs a personal Claude Code subscription login. If the bridge is offline the whole system
pauses. There is no horizontally scalable, isolated worker pool yet.

**E. Coordination is sequential, not a real team.**
"Roles" are ordered steps on a shared branch; writes are serialized. Multiple real agents with
memory, handoffs, and conflict resolution do not exist — so "the company" is a single pipeline,
not parallel teams, despite POWER mode naming.

**F. Verification proves the target's tests pass, not that the change is good.**
"QA" = run the target repo's test suite. There are no evals on the agent's own output quality, no
regression gates beyond that, and `done` explicitly means "outputs produced," not "released."

---

## 3. Gap analysis vs. "run HorizonVigil"

| Capability needed to run a prod security SaaS | Present? | Gap |
|---|---|---|
| Least-privilege, short-lived credentials per task | ✗ | Runner holds standing access |
| Mandatory PR + review, no direct prod writes | ✗ | Auto-approve + push allowed by config |
| Sandboxed, network-scoped execution | ✗ | Runs on a box with that box's full rights |
| Deep multi-repo code intelligence | ✗ | 30-dir README scan only |
| HA / durable state / horizontal workers | partial | Supabase state is durable; one bridge remains |
| Output-quality evals & regression gates | ✗ | Target tests only |
| Immutable audit trail + per-action cost | partial | Durable BigQuery operator audit; cost attribution remains |
| Staged rollout + health checks + auto-rollback | partial | Hooks exist; disabled by default |
| True multi-agent coordination/memory | ✗ | Sequential steps on one branch |
| Secret/IAM/prod change human gate | ✗ | Auto-approved in unattended mode |

---

## 3b. Implemented in this branch (Phase 0 + start of Phase 1)

The following landed on `add-demo-ai-project` (defaults are now **secure/opt-in**):

- **Executor no longer skips permissions** — `DEFAULT_CLAUDE_ARGS` drops
  `--dangerously-skip-permissions` for an explicit tool allowlist, MCP disabled,
  `--permission-mode acceptEdits` (`agent/app/executors/claude_code_local.py`).
- **Secure defaults** — `unattended_mode` and `auto_approve` now default to **false**
  (`agent/app/config.py`, `.env.example`); autonomy is opt-in.
- **Spend cap actually blocks** — exceeding the daily cap always requires approval
  (`agent/app/policies/engine.py`).
- **Always-human gate** — `secrets`, `iam`, `deploy_prod`, `dangerous_command` require a
  human even if someone force-enables unattended auto-approve (`ALWAYS_HUMAN_KINDS`).
- **PR-first policy** — `safety.yaml` set to `require_pull_request: true`,
  `auto_approve.enabled: false`, prod requires approval + PR; packet prompt tells the
  agent to open a reviewed PR and never push to protected branches / never self-merge.
- **Real code intelligence + CodeGraph wiring** — new
  `agent/app/services/code_intelligence.py` replaces the 30-dir scan with a language /
  manifest / module-map / repo inventory and detects a `.codegraph/` index; the mission
  packet and seeded goals now tell the agent to prefer `codegraph explore`.
- **Tests** — safety, bridge, production, approval and code-intelligence tests cover
  the controls above; GitHub CI is the authoritative Python 3.12/Linux gate.

Additional production hardening now landed:

- The Windows bridge derives permission flags locally and ignores packet-supplied
  permission modes; no execution path defaults to `--dangerously-skip-permissions`.
- The full unsupervised-production override was removed. Routine engineering may
  run unattended, but secrets, IAM, spend overrides, dangerous commands and
  production promotion retain an independent release-manager gate.
- Approval identity and role are enforced by the API, not only by the console.
- Production startup requires Supabase-compatible PostgreSQL, BigQuery audit
  delivery, a private GCS archive bucket, and GCP Secret Manager; SQLite and the
  local JSON secret store are development-only. Tables live in the private
  `agent_private` schema and the BigQuery exporter uses a durable outbox.
- GitHub CI now gates Python tests, the console production build, dependency
  audits, container builds, and a real Postgres private-schema smoke test. CodeQL
  was intentionally replaced by executable Supabase/BigQuery/GCS infrastructure.

Still open: wiring `requires_human_for` into the live release path, sandboxed per-task
credentials, and Phases 2–4 below.

## 4. Phased roadmap

Effort is rough, in **engineer-weeks (ew)**, assuming 1–2 senior engineers. Treat as order-of-magnitude.

### Phase 0 — Make it safe to even pilot (≈2–3 ew) — *prerequisite*
- Remove `--dangerously-skip-permissions`; drive Claude Code through an explicit **allowlist** of
  commands/paths instead of the denylist.
- Flip the shipped defaults: `UNATTENDED_MODE=false`, `AUTO_APPROVE=false`;
  `require_human_approval` must include `secrets`, `iam`, `deploy_prod`, `dangerous_command`.
- Enforce **mandatory PRs**: agent never merges; `allow_push_to_main` stays false and is also
  enforced at the Git host (branch protection), not just in regex.
- Hard spend cap that actually blocks.

### Phase 1 — Scoped supervised co-developer (≈4–6 ew)
- Per-task **short-lived credentials** (no standing prod access on the runner).
- Wire **CodeGraph** in as the code-intelligence layer; replace README-scan indexing.
- Structured, immutable **audit trail** with per-action cost attribution.
- Pilot on **one** low-risk HorizonVigil repo, PR-reviewed, humans approve every deploy.

### Phase 2 — Sandboxed, reliable execution (≈6–10 ew)
- Ephemeral, **network-restricted containers** per task; kill the single-Windows-bridge SPOF with
  a pool of sandboxed workers.
- Validate Supabase PITR/failover drills and add control-plane process HA.
- Output-quality **evals + regression gates**; staged rollout with real health checks and
  **auto-rollback** (the ops hooks exist but are off).

### Phase 3 — Multi-repo, multi-agent "company" (≈10–16 ew)
- Real agent memory, handoffs, and **worktree-per-agent** with merge-conflict resolution.
- Cross-repo dependency + test-impact awareness (needed for HorizonVigil's many repos).
- Policy-as-code with per-repo blast-radius limits; change-freeze and incident-aware pausing.

### Phase 4 — Supervised autonomy (ongoing)
- Progressive trust: expand the allowlist only where eval history + audit justify it.
- Human-on-the-loop remains for secrets/IAM/prod on a security product — **permanently**.

**Total to "trustworthy supervised autonomy across HorizonVigil": ≈22–35 ew**, phased so value
(Phase 1 pilot) lands early.

---

## 5. Recommendation

1. **Do not** point the current build, with current defaults, at production HorizonVigil repos.
2. **Do** keep it as a learning reference and, after Phase 0–1, pilot it as a **PR-reviewed
   co-developer on one non-critical repo**.
3. Re-evaluate "run the company" only after Phases 1–3 and a track record of audited, reverted-safe
   changes. For a security SaaS, the human gate on secrets/IAM/prod should never be removed.

The highest-leverage next step is **Phase 0**: a few weeks of work converts this from "unsafe to
run" into "safe to pilot," without which nothing else matters.
