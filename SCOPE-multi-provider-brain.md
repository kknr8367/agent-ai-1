# Scope — Multi-provider "brain" for demo-AI (bring-your-own LLM key)

**Goal:** let an operator supply **any** LLM API key (OpenRouter, OpenAI/ChatGPT, Anthropic,
Together, Groq, local/vLLM, …) and have the agent do real coding work with it, instead of being
locked to Claude Code on a subscription login.

**Status:** scope only. Not built. Estimated **~8–13 engineer-days** for a safe, usable v1
(single-repo pilot), excluding the output-quality eval gate it depends on.

---

## 1. Why this is a build, not a config flip

The agent's work (read/edit files, run tests, commit) is done by **Claude Code**, an *agentic
CLI* — a model **plus** a tool-use loop and a sandbox. A raw provider key (OpenRouter/OpenAI)
is only a **chat-completions endpoint**; it has no loop and no tools. So "use my OpenRouter key"
means building the loop + sandbox that Claude Code otherwise provides.

The codebase also pins Claude Code on purpose, so the build must unpin it deliberately:
- `agent/app/config.py`: `executor_mode: Literal["claude_code_local"]` (one value) + a validator
  that coerces `auto`/`anthropic_api`/`claude_api` back to it; `disable_anthropic_api = True`
  ("hard kill-switch").
- `agent/app/executors/anthropic_api.py`: always refuses.
- `agent/app/executors/claude_code_local.py`: company/living loops enqueue bridge packets here.
- `bridge/bridge_client.py`: `run_claude()` shells `claude` with a fixed tool allowlist; the
  sandbox (worktree, path scoping, `git_publish`, `_quality_checks`) lives here.

**There is already a designed extension point:** `agent/app/executors/plugin_base.py`
(`CodingAgentPlugin`) — *"pluggable AI coding backends … so agent_adopter can wire them without
changing the company/living loops."* v1 should implement that interface rather than invent new
structure.

## 2. Architecture decision

**Run the generic agent loop ON THE BRIDGE, reusing the existing sandbox (recommended).**
Keep the VM↔bridge split. Swap only the innermost step: where `_execute_packet` calls
`run_claude()` (Claude Code CLI), call a new `run_byo_agent()` that drives the operator's provider
through a tool-use loop — but inside the **same** worktree, **same** path scoping, **same**
`git_publish` / `_quality_checks`.

Rejected alternative: running the loop on the VM directly — simpler wiring, but it bypasses the
bridge sandbox entirely and puts raw file/exec power next to the public control plane. No.

## 3. Components to build

### 3a. Provider abstraction (OpenAI-compatible) — bridge side
One thin client; `base_url` + `api_key` + `model` cover most providers:
- OpenRouter: `https://openrouter.ai/api/v1`
- OpenAI/ChatGPT: `https://api.openai.com/v1`
- Anthropic (OpenAI-compat): `https://api.anthropic.com/v1`
- Together/Groq/local vLLM: their base URLs
Config (bridge env): `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, optional `LLM_MAX_STEPS`,
`LLM_MAX_TOKENS`. Must support the provider's tool/function-calling schema (the loop depends on it;
models without reliable tool-calling are out of scope for v1).

### 3b. Agentic tool-use loop — bridge side (`run_byo_agent`)
`system prompt + tool schema → model → parse tool calls → execute in worktree → feed results →
repeat` until "done" or budget hit. Tools, mirroring today's Claude Code allowlist **exactly**:
`read_file, list_dir, grep, write_file, edit_file` — **and nothing else**. No raw shell. Hard caps:
max steps, max tokens, wall-clock timeout, max files touched.

### 3c. Sandbox reuse (no new trust surface)
Plug into the current `_execute_packet` path so we inherit: detached worktree per packet, pinned
revision, `workspace_subdir` scoping, the "changes must stay inside the registered product" check,
`git_publish` (commit + push `autodev/*` only, no merge), and `_quality_checks` (the pinned,
revision-verified suite). The executor enforces path/scope limits — **never trust the model's tool
args**.

### 3d. Real cost metering (a bonus the current design can't do)
Provider responses carry token usage ⇒ `ExecutionResult.cost_usd` becomes real ⇒ wire it to
`Orchestrator.record_spend` so the **spend cap we hardened actually bites** (today it's always 0
under the subscription). Surface per-task cost in `/operations`.

### 3e. VM-side wiring
- `config.py`: add `executor_mode` value `"byo_provider"` (keep `claude_code_local` default);
  carry `brain`/provider id in the packet payload; relax `disable_anthropic_api` semantics to
  "no raw Anthropic HTTP from the VM" (the loop runs on the bridge, not the VM).
- `company_orchestrator._enqueue_claude`: stamp the chosen brain into the packet.
- `api/bridge.py`: packet payload already free-form; add a validated `brain` field; QA/`checks`
  packets unchanged.
- `_apply_coding_results`: unchanged (it validates evidence, not which model produced it).

## 4. Guardrails that MUST be preserved (you just exposed this on a public LB)

Non-negotiable, because a generic model has none of Claude Code's own safety training and the
prompt-injection surface grows (it now reads repo content and chooses tool calls):
- Tool allowlist enforced **by the executor**, not the model. No shell tool in v1.
- Worktree isolation, `autodev/*`-only push, no merge, no prod deploy — all retained.
- `ALWAYS_HUMAN_KINDS` (secrets/IAM/prod/dangerous/spend_override) still gate.
- `check_spend` wired into the loop now that cost is real; hard stop over cap.
- Per-packet step/token/time budgets; kill + report on breach.
- **Output-quality eval gate first.** Non-Claude models vary widely at tool-use and safe diffs;
  do **not** trust byo output on a public, unattended deploy until the Phase-2 eval/regression gate
  from `ASSESSMENT-horizonvigil.md` exists. This is a dependency, not optional.

## 5. Files

Add:
- `bridge/providers.py` — OpenAI-compatible client (base_url/key/model, tool-calling, usage).
- `bridge/byo_agent.py` — the tool-use loop + the 5 sandboxed tools.
- `agent/app/executors/byo_provider.py` — `CodingAgentPlugin` impl / executor shim.
- tests: loop budget + "tool args can't escape the worktree" + cost→spend-cap + provider-error paths.

Change:
- `bridge/bridge_client.py` — branch in `_execute_packet`: `brain == "byo_provider"` →
  `run_byo_agent()` else `run_claude()`.
- `agent/app/config.py` — executor-mode value, provider passthrough, kill-switch semantics.
- `agent/app/services/company_orchestrator.py` — stamp `brain` into the packet.
- `.env.example` / `bridge/.env` — `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` / budgets.

## 6. Effort & phasing

| Phase | Work | Est. |
|---|---|---|
| B1 | Provider client + tool-use loop + 5 sandboxed tools (bridge) | 3–5 d |
| B2 | Wire into `_execute_packet`, packet `brain`, config unpin | 1–2 d |
| B3 | Cost metering → spend cap; `/operations` surfacing | 1 d |
| B4 | Tests (sandbox-escape, budgets, provider errors) + docs | 2 d |
| B5 | **Dependency:** output-quality eval gate before trusting byo | (Phase-2, separate) |

~**8–13 ed** for B1–B4. B5 is the assessment's eval gate — required before public/unattended use.

## 7. Risks

- **Capability gap:** many non-Claude models are weaker at multi-step tool-use; v1 may churn or
  fail QA more often. Mitigation: budgets + the existing failure→repair→block loop.
- **Prompt injection** via repo content is a bigger deal without Claude Code's guardrails;
  executor-enforced tool limits + no-shell are the defense.
- **Safety-model dilution:** the value of the current design is that Claude Code is a hardened
  harness. Rolling our own loop re-implements that responsibility. On a **public, unattended** LB
  this is the main reason to gate v1 behind the eval + an IP allowlist / HTTPS first.

## 8. Recommendation

Build B1–B4 behind an **off-by-default** `executor_mode="byo_provider"`, pilot it on **one
low-risk repo** with the firewall locked to your IP (not the open LB), and do **not** enable it on
the public endpoint until B5 (evals) and Cloud Armor/HTTPS are in place.
