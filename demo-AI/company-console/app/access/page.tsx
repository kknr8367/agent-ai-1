"use client";

export default function AccessPage() {
  return (
    <main className="grid">
      <section className="panel" style={{ gridColumn: "1 / -1" }}>
        <h2>GCP VM ↔ Windows Server access</h2>
        <p className="muted">
          Control plane runs on a <strong>GCP Linux VM</strong>. Claude Code runs on{" "}
          <strong>Windows Server</strong> and reaches the agent over an outbound IAP SSH tunnel.
          Start the VM with <code>./scripts/start-production.sh --agent-only</code> to serve the agent and Mission Control.
        </p>
      </section>

      <section className="panel">
        <h2>1. Open IAP tunnel (Windows)</h2>
        <pre className="muted" style={{ whiteSpace: "pre-wrap" }}>
{`cd bridge\\windows
.\\Start-IapTunnel.ps1 -Instance cloudops-agent -Zone us-central1-a -NoProduct
# Agent API: http://127.0.0.1:8080
# Company console: http://127.0.0.1:3100`}
        </pre>
      </section>

      <section className="panel">
        <h2>2. Start Claude Code bridge</h2>
        <pre className="muted" style={{ whiteSpace: "pre-wrap" }}>
{`$env:AGENT_URL = "http://127.0.0.1:8080"
$env:BRIDGE_TOKEN = "<same as VM>"
$env:BRIDGE_WORKSPACE = "C:\\Work\\CloudOps"
.\\Start-Bridge.ps1 -KeepAwake
# Or let the scheduled task run its own tunnel at logon:
.\\Install-BridgeService.ps1 -Instance cloudops-agent -Zone us-central1-a`}
        </pre>
      </section>

      <section className="panel">
        <h2>3. POWER + company from UI</h2>
        <p className="muted">
          Enter the operator API token on Mission Control, register the codebase under Products,
          then queue a goal. Enable a QA-capable worker and configure a maintenance objective under
          Autopilot &amp; recovery for scheduled, revision-pinned delivery.
        </p>
      </section>

      <section className="panel">
        <h2>Docs</h2>
        <ul className="muted">
          <li>`bridge/windows/README.md` — Windows bridge</li>
          <li>`deploy/vm/README.md` — GCP VM deploy</li>
          <li>`agent/missions/cloudops-platform/PRD.md` — product PRD</li>
        </ul>
      </section>
    </main>
  );
}