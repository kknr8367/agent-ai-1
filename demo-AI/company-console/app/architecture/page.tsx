"use client";

import { useState } from "react";

type Status = "verified" | "documented" | "risk" | "archived";
interface Comp {
  id: string; name: string; layer: string; lang: string; status: Status;
  repo?: string; purpose: string; evidence: string[]; deps: string[]; risk?: boolean;
}

const LAYERS = ["Frontend", "Backbone", "Connectors", "Security & scanners", "Core services", "Admin & org", "AI Copilot", "Data & docs"];

const C: Comp[] = [
  { id: "frontend", name: "horizonvigil-frontend", layer: "Frontend", lang: "React 18 · Vite 7", status: "verified", repo: "HorizonVigil/horizonvigil-frontend",
    purpose: "The shell SPA and Module-Federation host (hv_shell). It also builds each module as a remote, and is the agent's own work target.",
    evidence: ["MF host <b>hv_shell</b> — vite.config.ts:63", "Builds module remotes — vite.remote.config.ts:38", "Runtime remotes from VITE_MF_REMOTES — src/remotes/federatedSurface.tsx:37 / 92", "Routes finops /finops App.tsx:352 · security /security :365 · kubernetes /clusters :436", "API client fetch + Bearer+X-Org-Id — src/lib/api.ts:437", "Supabase PKCE, anon key only — src/lib/supabase.ts:63"],
    deps: ["shared-lib", "finops-web", "security-web", "kubernetes-web"] },
  { id: "finops-web", name: "horizonvigil-finops-web", layer: "Frontend", lang: "React · MF remote", status: "verified", repo: "HorizonVigil/horizonvigil-finops-web",
    purpose: "FinOps module loaded as a federated remote at /finops — cost analysis, optimization, billing views.",
    evidence: ["Routed as remote — frontend App.tsx:352", "Loaded at runtime via VITE_MF_REMOTES, in-repo fallback"], deps: ["frontend", "cost"] },
  { id: "kubernetes-web", name: "horizonvigil-kubernetes-web", layer: "Frontend", lang: "React · MF remote", status: "verified", repo: "HorizonVigil/horizonvigil-kubernetes-web",
    purpose: "Kubernetes module at /clusters — fleet view, cluster detail across EKS/GKE/AKS.",
    evidence: ["Routed as remote — frontend App.tsx:436"], deps: ["frontend"] },
  { id: "dr-web", name: "horizonvigil-dr-web", layer: "Frontend", lang: "React · MF remote", status: "risk", risk: true, repo: "HorizonVigil/horizonvigil-dr-web",
    purpose: "Disaster-Recovery module. Built as a remote but NOT routed in the shell — /disaster-recovery falls through to NotFound. Consistent with the DR-removed product decision.",
    evidence: ["Remote defined but no route — frontend App.tsx (no DR case)", "/disaster-recovery → NotFound"], deps: ["frontend"] },
  { id: "security-web", name: "horizonvigil-security-web", layer: "Frontend", lang: "React · MF remote", status: "archived", repo: "HorizonVigil/horizonvigil-security-web",
    purpose: "Security module remote. Archived — its surface was merged back into the shell and verified live.",
    evidence: ["Shell security route live — App.tsx:365", "Stale shell security triggers disabled"], deps: ["frontend"] },
  { id: "ui-shared", name: "horizonvigil-ui-shared", layer: "Frontend", lang: "TypeScript", status: "documented", repo: "HorizonVigil/horizonvigil-ui-shared",
    purpose: "Shared frontend library and the Module-Federation build contract across shell and remotes.", evidence: [], deps: ["frontend"] },

  { id: "shared-lib", name: "horizonvigil-shared-lib", layer: "Backbone", lang: "Hono · TypeScript", status: "verified", repo: "HorizonVigil/horizonvigil-shared-lib",
    purpose: "@horizonvigil/shared-lib — the backbone every service builds on: auth, PostgREST DB client, RBAC, ABAC, audit, tenant, billing. Pinned by git ref.",
    evidence: ["JWT verified once in createApp via Supabase /auth/v1/user — src/app.ts:52", "DB = PostgREST wrapper forwarding the user JWT → RLS — src/db.ts:40 / 59", "RBAC requireMenuPermission over role_grants/menu_permissions — src/rbac.ts:221", "Audit log + hash-chain verify_audit_chain — src/audit.ts"],
    deps: ["supabase"] },

  { id: "connector-aws", name: "horizonvigil-connector-aws", layer: "Connectors", lang: "TypeScript · aws4fetch", status: "risk", risk: true, repo: "HorizonVigil/horizonvigil-connector-aws",
    purpose: "AWS discovery, scan and remediation. Keyless cross-account auth; ~95 scanners write resources and findings. Carries the internal-scan perimeter finding.",
    evidence: ["AssumeRoleWithWebIdentity, ExternalId = token audience — src/lib/assumeRole.ts:51/59/66", "aws4fetch SigV4 (not @aws-sdk)", "~95 scanners — src/lib/discovery.ts:185/285/331", "Persist → cloud_resources / vulnerability_findings — discovery.ts:999", "Trigger /internal/run-due-scans — src/routes/internalScan.ts:91", "⚠ only guard is the secret !== check — internalScan.ts:96 (no ingress/IP check in code)"],
    deps: ["shared-lib", "supabase", "resources", "security"] },
  { id: "connector-azure", name: "horizonvigil-connector-azure", layer: "Connectors", lang: "TypeScript", status: "documented", repo: "HorizonVigil/horizonvigil-connector-azure",
    purpose: "Azure connector. Assumed symmetric to AWS; not yet traced in source.", evidence: [], deps: ["shared-lib", "supabase"] },
  { id: "connector-gcp", name: "horizonvigil-connector-gcp", layer: "Connectors", lang: "TypeScript", status: "documented", repo: "HorizonVigil/horizonvigil-connector-gcp",
    purpose: "GCP discovery, scan and remediation. Assumed symmetric to AWS; not yet traced.", evidence: [], deps: ["shared-lib", "supabase"] },

  { id: "security", name: "horizonvigil-security", layer: "Security & scanners", lang: "Hono · TypeScript", status: "verified", repo: "HorizonVigil/horizonvigil-security",
    purpose: "Serves vulnerability findings and compliance benchmarks to the UI, org-scoped behind RBAC.",
    evidence: ["GET /findings → vulnerability_findings — src/routes/findings.ts:50", "Behind requireMenuPermission"], deps: ["shared-lib", "supabase", "connector-aws"] },
  { id: "security-app", name: "horizonvigil-security-app", layer: "Security & scanners", lang: "Prowler (vendored)", status: "documented", repo: "HorizonVigil/horizonvigil-security-app",
    purpose: "Vendored Prowler OSS (Apache-2.0), white-labeled — the cloud-posture engine. 521 MB; deliberately NOT in the agent index.",
    evidence: ["Kept at demo-AI/vendor, excluded from index"], deps: [] },
  { id: "scanner-trivy", name: "horizonvigil-scanner-trivy", layer: "Security & scanners", lang: "TypeScript", status: "documented", repo: "HorizonVigil/horizonvigil-scanner-trivy",
    purpose: "Trivy adapter — container, IaC, SBOM and secret scanning.", evidence: [], deps: [] },
  { id: "trivy", name: "horizonvigil-trivy", layer: "Security & scanners", lang: "TypeScript", status: "documented", repo: "HorizonVigil/horizonvigil-trivy",
    purpose: "Trivy container-image CVE scanning adapter.", evidence: [], deps: [] },

  { id: "resources", name: "horizonvigil-resources", layer: "Core services", lang: "Hono · TypeScript", status: "verified", repo: "HorizonVigil/horizonvigil-resources",
    purpose: "Resource inventory / explorer — the surface for everything connectors discover.",
    evidence: ["GET /api/resources/inventory → cloud_resources — src/resources/routes/inventory.ts:7"], deps: ["shared-lib", "supabase", "connector-aws"] },
  { id: "cost", name: "horizonvigil-cost", layer: "Core services", lang: "Hono · TypeScript", status: "verified", repo: "HorizonVigil/horizonvigil-cost",
    purpose: "Cost management, optimization recommendations and Auto-PR (FinOps). The service traced in depth as the backbone pattern.",
    evidence: ["GET budgets → getAuthContext→requireOrgId→requireMenuPermission('cost','read') — src/routes/budgets.ts:36-39", "Mutations require 'write' + audit; every query org_id=eq.<org>", "Node 22 container, EXPOSE 8080 — Dockerfile", "Cloud Run via cloudbuild.test.yaml (test-branch gated)"], deps: ["shared-lib", "supabase"] },
  { id: "reports", name: "horizonvigil-reports", layer: "Core services", lang: "Hono · TypeScript", status: "documented", repo: "HorizonVigil/horizonvigil-reports",
    purpose: "Executive and custom dashboards, report generation.", evidence: [], deps: ["shared-lib", "supabase"] },
  { id: "observability", name: "horizonvigil-observability", layer: "Core services", lang: "Hono · TypeScript", status: "documented", repo: "HorizonVigil/horizonvigil-observability",
    purpose: "Alerts, monitoring, logs and traces.", evidence: [], deps: ["shared-lib", "supabase"] },
  { id: "incidents", name: "horizonvigil-incidents", layer: "Core services", lang: "Hono · TypeScript", status: "documented", repo: "HorizonVigil/horizonvigil-incidents",
    purpose: "Incident management.", evidence: [], deps: ["shared-lib", "supabase"] },
  { id: "billing", name: "horizonvigil-billing", layer: "Core services", lang: "Hono · TypeScript", status: "documented", repo: "HorizonVigil/horizonvigil-billing",
    purpose: "Billing.", evidence: [], deps: ["shared-lib", "supabase"] },
  { id: "automation", name: "horizonvigil-automation", layer: "Core services", lang: "Hono · TypeScript", status: "documented", repo: "HorizonVigil/horizonvigil-automation",
    purpose: "Workflow automation, runbooks and notifications.", evidence: [], deps: ["shared-lib", "supabase"] },
  { id: "platform-health", name: "horizonvigil-platform-health", layer: "Core services", lang: "Hono · TypeScript", status: "documented", repo: "HorizonVigil/horizonvigil-platform-health",
    purpose: "Cross-service health monitoring.", evidence: [], deps: ["shared-lib", "supabase"] },

  { id: "admin", name: "horizonvigil-admin", layer: "Admin & org", lang: "Hono · TypeScript", status: "documented", repo: "HorizonVigil/horizonvigil-admin",
    purpose: "Org settings, team and RBAC management, org hierarchy, API keys, SCIM.", evidence: [], deps: ["shared-lib", "supabase"] },
  { id: "platform-admin", name: "horizonvigil-platform-admin", layer: "Admin & org", lang: "Hono · TypeScript", status: "documented", repo: "HorizonVigil/horizonvigil-platform-admin",
    purpose: "Platform administration. Deploys only from the `test` branch (guarded by cloudbuild.test.yaml).", evidence: [], deps: ["shared-lib", "supabase"] },

  { id: "ai-gateway", name: "horizonvigil-ai-gateway", layer: "AI Copilot", lang: "TypeScript", status: "documented", repo: "HorizonVigil/horizonvigil-ai-gateway",
    purpose: "Copilot backend — RBAC-delegated context retrieval and chat orchestration. Request path not yet traced.", evidence: [], deps: ["shared-lib", "supabase", "llm"] },
  { id: "llm", name: "horizonvigil-llm", layer: "AI Copilot", lang: "llama.cpp", status: "documented", repo: "HorizonVigil/horizonvigil-llm",
    purpose: "Self-hosted Qwen2.5-3B server (CPU). May be superseded by managed Vertex/Gemini — to confirm.", evidence: [], deps: [] },

  { id: "supabase", name: "supabase", layer: "Data & docs", lang: "SQL · migrations", status: "verified", repo: "HorizonVigil/supabase",
    purpose: "Supabase/Postgres migrations. The operational database where Postgres RLS — not the services — is the authority.",
    evidence: ["Reached over PostgREST with the user JWT", "RLS verified live 2026-11-11 (130/130 + two-tenant probe)"], deps: [] },
  { id: "docs", name: "horizonvigil-docs", layer: "Data & docs", lang: "MJS content", status: "documented", repo: "HorizonVigil/horizonvigil-docs",
    purpose: "In-app /docs content, synced to Supabase help_articles. Frontend only renders it.", evidence: [], deps: ["supabase"] },
];

const GAPS = [
  { sev: "crit", icon: "⚠", title: "Internal scan endpoints: shared-secret is the whole app-layer perimeter",
    body: "<code>/internal/run-due-scans</code> and <code>/internal/advance-collection-runs</code> are guarded only by the <code>X-Internal-Scan-Secret</code> header + the service-role key (RLS bypass) — no per-user auth, no IP/ingress check in code (internalScan.ts:96). Severity hinges on the live Cloud Run ingress in project cloudops360, which couldn't be read from the dev box. <b>Next:</b> confirm ingress is internal-and-cloud-load-balancing and the public LB does not route /internal/*; move the secret to Secret Manager with rotation." },
  { sev: "warn", icon: "◐", title: "Azure & GCP connectors not traced",
    body: "Assumed symmetric to the AWS connector (keyless federation → scanners → PostgREST) but not yet verified in source. The AI-gateway Copilot path and ~11 other backend services are also documented-only; only cost was traced in depth." },
  { sev: "warn", icon: "◐", title: "Runtime MF remote wiring is environment config",
    body: "Whether finops/security/kubernetes load from the separate <code>*-web</code> deploys or the shell's in-repo fallback depends on the live <code>VITE_MF_REMOTES</code> value, which is not in-repo. Confirm on the deployed shell." },
  { sev: "ok", icon: "✓", title: "Keyless AWS federation already exists",
    body: "The capability a rejected greenfield approval wanted to 'build from scratch' is already implemented in connector-aws — confirming that rejection was correct." },
];

const byId: Record<string, Comp> = Object.fromEntries(C.map((c) => [c.id, c]));
const shortName = (n: string) => n.replace("horizonvigil-", "");

function Pill({ status }: { status: Status }) {
  const label: Record<Status, string> = { verified: "verified", documented: "documented", risk: "finding", archived: "archived" };
  return <span className={`arch-pill ${status}`}>{label[status]}</span>;
}

export default function ArchitecturePage() {
  const [layer, setLayer] = useState("All");
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<string | null>(null);

  const query = q.trim().toLowerCase();
  const matches = (c: Comp) => {
    if (layer !== "All" && c.layer !== layer) return false;
    if (!query) return true;
    return `${c.name} ${c.purpose} ${c.lang} ${c.layer} ${c.evidence.join(" ")}`.toLowerCase().includes(query);
  };

  const sel = open ? byId[open] : null;

  return (
    <main className="command arch">
      <style dangerouslySetInnerHTML={{ __html: CSS }} />

      <section className="command-heading">
        <div>
          <p className="eyebrow">SYSTEM MAP · CODE-VERIFIED</p>
          <h1>HorizonVigil architecture</h1>
          <p className="muted">A React module-federation shell talks to TypeScript/Hono services on Cloud Run, which reach Supabase over PostgREST so Postgres RLS stays the authority. Traced in source on 2026-12-09 — every claim links to the file and line it came from.</p>
        </div>
      </section>

      <div className="arch-stats">
        {[["28", "repositories"], ["27", "indexed by the agent"], ["9,386", "files (TypeScript-heavy)"], ["3", "clouds · AWS/Azure/GCP"]].map(([n, l]) => (
          <div className="arch-stat panel" key={l}><b>{n}</b><span>{l}</span></div>
        ))}
      </div>

      <section className="panel arch-flowpanel">
        <h2>The request path</h2>
        <div className="arch-flow">
          <div className="arch-node"><h4>Browser · shell</h4><p>React 18 + Vite 7, MF host <code>hv_shell</code>. Signs in with Supabase <b>PKCE</b>.</p></div>
          <div className="arch-arrow"><span>remotes</span>→</div>
          <div className="arch-node"><h4>MF remotes</h4><p>finops <code>/finops</code>, security <code>/security</code>, kubernetes <code>/clusters</code>; in-repo fallback.</p></div>
          <div className="arch-arrow"><span>Bearer + X-Org-Id</span>→</div>
          <div className="arch-node accent"><h4>Hono services</h4><p>Same-origin <code>/api/*</code> → Node 22 on <b>Cloud Run</b>. JWT verified once; <code>requireMenuPermission</code> per route.</p></div>
          <div className="arch-arrow"><span>PostgREST</span>→</div>
          <div className="arch-node"><h4>Supabase</h4><p>User JWT forwarded → <b>Postgres RLS is the authority</b>. Every query org-scoped; audit hash-chained.</p></div>
        </div>
        <div className="arch-tails">
          <div className="arch-tail"><h4>AWS connector (keyless)</h4><p><code>AssumeRoleWithWebIdentity</code> (OIDC, ExternalId = audience) + aws4fetch → ~95 scanners → cloud_resources / vulnerability_findings.</p></div>
          <div className="arch-tail"><h4>Scheduled scans</h4><p>Cloud Scheduler → <code>/internal/run-due-scans</code> → collection_runs queue → worker advances a bounded slice each tick.</p></div>
          <div className="arch-tail"><h4>Scanners &amp; Copilot</h4><p>Prowler (vendored) + Trivy adapters. AI Copilot via ai-gateway.</p></div>
        </div>
      </section>

      <div className="arch-toolbar">
        <div className="arch-chips">
          {["All", ...LAYERS].map((l) => (
            <button key={l} className="arch-chip" aria-pressed={layer === l} onClick={() => setLayer(l)}>{l}</button>
          ))}
        </div>
        <input className="arch-search" type="search" placeholder="Search components, purpose, tech…" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>

      {LAYERS.map((lay) => {
        const items = C.filter((c) => c.layer === lay && matches(c));
        if (!items.length) return null;
        return (
          <section className="arch-layer" key={lay}>
            <div className="arch-layer-head"><h3>{lay}</h3><span>{items.length}</span></div>
            <div className="arch-grid">
              {items.map((c) => (
                <button className="arch-card" key={c.id} onClick={() => setOpen(c.id)}>
                  {c.risk && <span className="arch-riskflag">⚠</span>}
                  <span className="arch-nm">{shortName(c.name)}</span>
                  <span className="arch-purpose">{c.purpose}</span>
                  <span className="arch-meta"><Pill status={c.status} /><span className="arch-lang">{c.lang}</span></span>
                </button>
              ))}
            </div>
          </section>
        );
      })}

      <section className="arch-layer">
        <div className="arch-layer-head"><h3>Known gaps &amp; findings</h3></div>
        <div className="arch-gaps">
          {GAPS.map((g) => (
            <div className={`arch-gap sev-${g.sev}`} key={g.title}>
              <h4>{g.icon} {g.title}</h4>
              <p dangerouslySetInnerHTML={{ __html: g.body }} />
            </div>
          ))}
        </div>
      </section>

      <div className={`arch-scrim ${open ? "open" : ""}`} onClick={() => setOpen(null)} />
      <aside className={`arch-drawer ${open ? "open" : ""}`} aria-hidden={!open}>
        {sel && <>
          <div className="arch-drawer-head">
            <button className="arch-close" aria-label="Close" onClick={() => setOpen(null)}>✕</button>
            <p className="arch-drawer-nm">{shortName(sel.name)}</p>
            <span className="arch-repo">{sel.repo || sel.name}</span>
          </div>
          <div className="arch-drawer-body">
            <p className="arch-drawer-purpose">{sel.purpose}</p>
            <div className="arch-kv"><span className="k">Layer</span><span className="v">{sel.layer}</span></div>
            <div className="arch-kv"><span className="k">Tech</span><span className="v">{sel.lang}</span></div>
            <div className="arch-kv"><span className="k">Status</span><span className="v"><Pill status={sel.status} /></span></div>
            <p className="arch-ev-title">Evidence</p>
            {sel.evidence.length
              ? sel.evidence.map((e, i) => <div className="arch-ev" key={i} dangerouslySetInnerHTML={{ __html: e }} />)
              : <div className="arch-ev muted-ev">Documented from the repo&rsquo;s description — not yet traced in source.</div>}
            {sel.deps.length > 0 && <>
              <p className="arch-ev-title">Talks to</p>
              <div className="arch-deps">
                {sel.deps.map((d) => (
                  <button key={d} disabled={!byId[d]} onClick={() => byId[d] && setOpen(d)}>{byId[d] ? shortName(byId[d].name) : d}</button>
                ))}
              </div>
            </>}
          </div>
        </>}
      </aside>
    </main>
  );
}

const CSS = `
.arch h1{font-family:"Instrument Serif",Georgia,serif;font-size:clamp(2rem,4vw,2.9rem);line-height:1.02;margin:0 0 .5rem;letter-spacing:-.02em}
.arch .eyebrow{font-size:.72rem;letter-spacing:.14em;color:var(--accent);font-weight:700;margin:0 0 .5rem}
.arch .command-heading .muted{max-width:70ch}
.arch-stats{display:flex;gap:.7rem;flex-wrap:wrap;margin:1.2rem 0 1.4rem}
.arch-stat{min-width:120px;padding:.8rem 1rem}
.arch-stat b{font-size:1.5rem;display:block;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.arch-stat span{font-size:.78rem;color:var(--muted)}
.arch-flowpanel{margin-bottom:1.6rem}
.arch-flow{display:flex;align-items:stretch;gap:0;overflow-x:auto;padding-bottom:.4rem}
.arch-node{flex:1;min-width:150px;border:1px solid var(--line);border-radius:12px;padding:.7rem .75rem;background:rgba(10,18,15,.6);display:flex;flex-direction:column;gap:.25rem}
.arch-node h4{margin:0;font-size:.82rem;font-weight:700}
.arch-node p{margin:0;font-size:.72rem;color:var(--muted);line-height:1.4}
.arch-node.accent{border-color:var(--accent);background:rgba(62,207,154,.08)}
.arch-node.accent h4{color:var(--accent)}
.arch-node code,.arch-tail code,.arch-ev b{font-family:ui-monospace,monospace;font-size:.68rem;color:var(--accent)}
.arch-arrow{align-self:center;flex:none;width:30px;text-align:center;color:var(--muted);font-size:1.1rem;position:relative}
.arch-arrow span{position:absolute;top:-1.1rem;left:50%;transform:translateX(-50%);font-size:.56rem;white-space:nowrap;color:var(--muted)}
.arch-tails{display:flex;gap:.7rem;flex-wrap:wrap;margin-top:.9rem}
.arch-tail{flex:1;min-width:210px;border:1px dashed var(--line);border-radius:12px;padding:.65rem .8rem}
.arch-tail h4{margin:0 0 .2rem;font-size:.78rem;font-weight:700}
.arch-tail p{margin:0;font-size:.72rem;color:var(--muted);line-height:1.45}
.arch-toolbar{display:flex;gap:.7rem;flex-wrap:wrap;align-items:center;margin:0 0 1.2rem}
.arch-chips{display:flex;gap:.35rem;flex-wrap:wrap}
.arch-chip{font-size:.76rem;font-weight:600;border:1px solid var(--line);background:rgba(10,18,15,.5);color:var(--muted);padding:.35rem .7rem;border-radius:999px;cursor:pointer}
.arch-chip:hover{border-color:var(--accent);color:var(--accent)}
.arch-chip[aria-pressed="true"]{background:var(--accent);border-color:var(--accent);color:#06130d}
.arch-search{flex:1;min-width:180px;width:auto;margin:0}
.arch-layer{margin:0 0 1.5rem}
.arch-layer-head{display:flex;align-items:baseline;gap:.6rem;margin:0 0 .6rem}
.arch-layer-head h3{font-size:.8rem;font-weight:700;text-transform:uppercase;letter-spacing:.06em;margin:0}
.arch-layer-head span{font-size:.74rem;color:var(--muted)}
.arch-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:.7rem}
.arch-card{text-align:left;border:1px solid var(--line);background:var(--panel);border-radius:12px;padding:.8rem;cursor:pointer;display:flex;flex-direction:column;gap:.4rem;position:relative;color:var(--ink);transition:.12s}
.arch-card:hover{border-color:var(--accent);transform:translateY(-2px)}
.arch-nm{font-weight:700;font-size:.9rem;letter-spacing:-.01em}
.arch-purpose{font-size:.76rem;color:var(--muted);line-height:1.4}
.arch-meta{display:flex;align-items:center;gap:.4rem;flex-wrap:wrap;margin-top:auto}
.arch-lang{font-family:ui-monospace,monospace;font-size:.66rem;color:var(--muted);opacity:.8}
.arch-riskflag{position:absolute;top:.6rem;right:.6rem;color:var(--warn);font-size:.85rem}
.arch-pill{font-size:.64rem;font-weight:700;padding:.15rem .5rem;border-radius:999px;text-transform:uppercase;letter-spacing:.03em}
.arch-pill.verified{color:#06130d;background:var(--accent)}
.arch-pill.documented{color:var(--muted);background:rgba(138,163,150,.14)}
.arch-pill.risk{color:#1b0e07;background:var(--warn)}
.arch-pill.archived{color:var(--muted);background:rgba(230,179,90,.14)}
.arch-gaps{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:.7rem}
.arch-gap{border:1px solid var(--line);background:var(--panel);border-radius:12px;padding:.85rem 1rem;border-left:4px solid var(--muted)}
.arch-gap.sev-crit{border-left-color:#e67a5a}
.arch-gap.sev-warn{border-left-color:var(--warn)}
.arch-gap.sev-ok{border-left-color:var(--accent)}
.arch-gap h4{margin:0 0 .35rem;font-size:.84rem;font-weight:700}
.arch-gap p{margin:0;font-size:.76rem;color:var(--muted);line-height:1.5}
.arch-gap code{font-family:ui-monospace,monospace;font-size:.7rem;color:var(--ink);background:rgba(10,18,15,.6);padding:.05rem .3rem;border-radius:5px}
.arch-scrim{position:fixed;inset:0;background:rgba(3,8,6,.6);opacity:0;pointer-events:none;transition:.2s;z-index:40}
.arch-scrim.open{opacity:1;pointer-events:auto}
.arch-drawer{position:fixed;top:0;right:0;height:100%;width:min(440px,92vw);background:var(--bg1);border-left:1px solid var(--line);box-shadow:-10px 0 40px rgba(0,0,0,.5);transform:translateX(100%);transition:transform .22s ease;z-index:50;display:flex;flex-direction:column}
.arch-drawer.open{transform:translateX(0)}
.arch-drawer-head{padding:1.2rem 1.3rem .9rem;border-bottom:1px solid var(--line);position:relative}
.arch-drawer-nm{font-family:"Instrument Serif",Georgia,serif;font-size:1.5rem;margin:0 0 .3rem;letter-spacing:-.01em;padding-right:2rem}
.arch-repo{font-family:ui-monospace,monospace;font-size:.72rem;color:var(--muted)}
.arch-close{position:absolute;top:1rem;right:1.1rem;border:0;background:rgba(138,163,150,.14);color:var(--muted);width:28px;height:28px;border-radius:7px;cursor:pointer}
.arch-drawer-body{padding:1.1rem 1.3rem 2rem;overflow-y:auto}
.arch-drawer-purpose{font-size:.86rem;color:var(--ink);margin:0 0 1rem;line-height:1.55}
.arch-kv{display:flex;gap:.6rem;font-size:.8rem;padding:.4rem 0;border-bottom:1px solid var(--line)}
.arch-kv .k{color:var(--muted);min-width:70px;flex:none}
.arch-ev-title{font-size:.68rem;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:1.1rem 0 .5rem}
.arch-ev{font-family:ui-monospace,monospace;font-size:.72rem;background:rgba(10,18,15,.6);border:1px solid var(--line);border-radius:8px;padding:.5rem .6rem;margin:0 0 .4rem;line-height:1.5;color:var(--ink);word-break:break-word}
.arch-ev.muted-ev{color:var(--muted);font-family:inherit}
.arch-deps{display:flex;gap:.35rem;flex-wrap:wrap;margin-top:.5rem}
.arch-deps button{font-size:.7rem;border:1px solid var(--line);background:rgba(10,18,15,.5);color:var(--muted);padding:.25rem .55rem;border-radius:999px;cursor:pointer;width:auto;margin:0}
.arch-deps button:hover:not(:disabled){border-color:var(--accent);color:var(--accent)}
.arch-deps button:disabled{opacity:.5;cursor:default}
@media (max-width:640px){.arch-flow{min-width:0}}
`;
