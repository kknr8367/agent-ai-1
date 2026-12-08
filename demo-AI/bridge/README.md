# Claude Code laptop bridge (GCP VM brain link)

Connects your **Claude Code subscription** to the agent on a **GCP VM**.  
No Anthropic API keys. The VM cannot think without this bridge.

## Flow
1. IAP tunnel → `localhost:8080`  
2. Bridge heartbeats + claims work packets  
3. Runs `claude -p …` on the laptop  
4. Commits + pushes `autodev/cloudops`  
5. VM pulls and advances the mission  

## Run
```bash
gcloud compute start-iap-tunnel cloudops-agent 8080 \
  --local-host-port=localhost:8080 --zone ZONE

export BRIDGE_TOKEN=…   # same as VM
make bridge-awake       # caffeinate + bridge (macOS)
# or: make bridge-prod
```

Keep the laptop awake. Sleep = missions pause (by design).

Optional worker capabilities: open-source security gates (gitleaks, Semgrep,
OSV-Scanner, OWASP ZAP baseline) and allowlisted MCP tools (Playwright, GitHub
read-only) for the audit roles. See the
[Windows runbook](windows/README.md#enable-open-source-security-gates-optional).

## Bring-your-own provider (optional, off by default)

Instead of Claude Code, the bridge can drive **any OpenAI-compatible provider**
(OpenRouter, OpenAI, Together, Groq, local vLLM, …) through its own sandboxed
tool-use loop (`providers.py` + `byo_agent.py`). It uses the **same** worktree,
path scoping, `autodev/*`-only push and quality checks — only the inner coding
step changes. The provider must support function/tool calling.

Set these in the **bridge** environment only (never in chat or git):

```bash
export BRIDGE_BRAIN=byo_provider                       # unset/anything else = Claude Code
export LLM_BASE_URL=https://openrouter.ai/api/v1       # provider's OpenAI-compatible base
export LLM_API_KEY=sk-...                               # your key — bridge env only
export LLM_MODEL=anthropic/claude-sonnet-4.5            # a current tool-calling model slug
# optional budgets:
export LLM_MAX_STEPS=24     # max model turns per packet
export LLM_MAX_FILES=40     # max files a packet may touch
```

`requirements.txt` includes `httpx` (imported lazily, so Claude-only workers are
unaffected). Guardrails: file tools only — no shell; tool paths are confined to
the packet worktree by the executor, not trusted from the model. **Pilot behind
an IP-scoped firewall, not a public endpoint**, until output-quality evals exist.

### Letting the control plane pick the brain per mission (B2)

The control plane stamps a `brain` on every work packet. It is chosen by the VM
setting `DEFAULT_BRAIN` (`claude_code_subscription` | `byo_provider`), overridable
per product via `Product.meta["brain"]`. By default the **bridge ignores** the
packet's brain and obeys its own `BRIDGE_BRAIN` (the operator is the trust
boundary). To let missions drive the choice, set on the bridge:

```bash
export BRIDGE_ALLOW_PACKET_BRAIN=1   # honor the packet's brain field
```

With it set, a packet stamped `byo_provider` runs the byo loop and one stamped
`claude_code_subscription` runs Claude Code — both still need their respective
backends configured on the bridge (LLM_* for byo, the `claude` CLI for Claude).
