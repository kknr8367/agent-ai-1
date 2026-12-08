"use client";

import { useEffect, useState } from "react";
import { companyFetch } from "@/lib/api";

type Registry = {
  primary?: string;
  adoption_policy?: string[];
  agents?: Array<{
    id: string;
    name: string;
    status: string;
    transport?: string;
    description?: string;
    adopt_when?: string;
    license_spdx?: string;
  }>;
  self_upgrade?: { enabled?: boolean; note?: string };
};

type Providers = {
  openrouter: {
    enabled: boolean;
    configured: boolean;
    model: string;
    fallbacks: string[];
    role: string;
  };
  claude_code: { enabled: boolean; role: string };
  operator_auth_separate: boolean;
};

export default function AgentsPage() {
  const [reg, setReg] = useState<Registry | null>(null);
  const [need, setNeed] = useState("parallel sandbox swarm");
  const [rec, setRec] = useState<string>("");
  const [providers, setProviders] = useState<Providers | null>(null);
  const [providerTest, setProviderTest] = useState("");

  useEffect(() => {
    companyFetch<Registry>("/api/agents/registry")
      .then(setReg)
      .catch(() => setReg(null));
    companyFetch<Providers>("/api/providers")
      .then(setProviders)
      .catch(() => setProviders(null));
  }, []);

  async function testOpenRouter() {
    setProviderTest("Testing…");
    try {
      const out = await companyFetch<{ ok: boolean; model?: string }>("/api/providers/openrouter/test", {
        method: "POST",
      });
      setProviderTest(out.ok ? `Connected · ${out.model || "routed model"}` : "Unexpected provider response");
    } catch (e) {
      setProviderTest(String(e));
    }
  }

  async function recommend() {
    try {
      const out = await companyFetch<{ recommended: { name?: string; id?: string } | null }>(
        "/api/agents/adopt/recommend",
        { method: "POST", body: JSON.stringify({ need }) },
      );
      setRec(
        out.recommended
          ? `${out.recommended.name} (${out.recommended.id})`
          : "No available plugin — stay on Claude Code",
      );
    } catch (e) {
      setRec(String(e));
    }
  }

  return (
    <main className="grid">
      <section className="panel" style={{ gridColumn: "1 / -1" }}>
        <h2>AI Agent Registry</h2>
        <p className="muted">
          Primary executor: <strong>{reg?.primary || "claude_code_local"}</strong>. Alternatives
          are catalog entries for evaluation, not installed or running executors.
        </p>
        <p className="muted">{reg?.self_upgrade?.note}</p>
        <div className="grid" style={{ marginTop: "1rem" }}>
          {(reg?.agents || []).map((a) => (
            <div key={a.id} className="role">
              <strong>{a.name}</strong>
              <span>
                `{a.id}` · {a.status} · {a.transport || "n/a"}
                {a.license_spdx ? ` · ${a.license_spdx}` : ""}
              </span>
              <p className="muted">{a.description}</p>
              <p className="muted">Adopt when: {a.adopt_when}</p>
            </div>
          ))}
        </div>
      </section>

      <section className="panel" style={{ gridColumn: "1 / -1" }}>
        <h2>Model providers</h2>
        <p className="muted">
          Mission Control login and model-provider credentials are separate. Provider keys remain
          server-side and are never stored in this browser.
        </p>
        <div className="grid" style={{ marginTop: "1rem" }}>
          <div className="role">
            <strong>OpenRouter reasoning</strong>
            <span>
              {providers?.openrouter.enabled ? "enabled" : "disabled"} · {providers?.openrouter.configured ? "key configured" : "key missing"}
            </span>
            <p className="muted">Model: {providers?.openrouter.model || "openrouter/auto"}</p>
            <button
              type="button"
              onClick={testOpenRouter}
              disabled={!providers?.openrouter.configured}
            >
              Test OpenRouter
            </button>
            {providerTest && <p className="muted">{providerTest}</p>}
          </div>
          <div className="role">
            <strong>Claude Code tools</strong>
            <span>{providers?.claude_code.enabled ? "enabled" : "disabled"} · repository worker</span>
            <p className="muted">OpenRouter plans and reports; the restricted bridge edits and verifies code.</p>
          </div>
        </div>
      </section>

      <section className="panel">
        <h2>Recommend adopter</h2>
        <input
          value={need}
          onChange={(e) => setNeed(e.target.value)}
          style={{ width: "100%", marginBottom: "0.75rem" }}
          placeholder="What do you need?"
        />
        <button type="button" onClick={recommend}>
          Recommend plugin
        </button>
        {rec && <p className="muted" style={{ marginTop: "0.75rem" }}>{rec}</p>}
      </section>

      <section className="panel">
        <h2>Adoption policy</h2>
        <ul className="muted">
          {(reg?.adoption_policy || []).map((p) => (
            <li key={p}>{p}</li>
          ))}
        </ul>
      </section>
    </main>
  );
}
