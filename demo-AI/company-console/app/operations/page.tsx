"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { companyFetch, type Overview } from "@/lib/api";

type Run = {
  id: number; kind: string; state: string; created_at: string;
  options: Record<string, string | number>; evidence: Record<string, string | number | boolean | null>;
};
type Ops = {
  runs: Run[]; checks: Record<string, string>; profiles: Record<string, { requests: number; workers: number }>;
  load_configured: boolean; release_configured: boolean; prod_release_enabled: boolean;
  disk: { free_bytes: number; used_percent: number; watermark_percent: number; pressure: boolean };
};
type Diagnostics = {
  status: "degraded" | "healthy"; production_mode: boolean; alerts: string[];
  scheduler: Record<string, { healthy: boolean; last_success_at: string | null }>;
};
type Identity = { name: string; role: "viewer" | "operator" | "release_manager" };
type ReleasePolicy = {
  auto_promote_enabled: boolean; require_staging_success: boolean; protected_paths: string[];
  set_by: string; updated_at: string;
  staging_policy_allows_auto_deploy: boolean; staging_auto_deploy_configured: boolean;
};
const alertText: Record<string, string> = {
  worker_offline: "Windows worker offline", qa_worker_unavailable: "No QA worker for scheduled work",
  autopilot_blocked: "Autopilot needs recovery", expired_leases: "Work leases expired",
  release_needs_reconciliation: "A running release needs reconciliation", disk_pressure: "Data volume above watermark",
  "scheduler:company": "Company scheduler has not completed a recent tick",
  "scheduler:watchdog": "Recovery watchdog has not completed a recent tick",
};
const labels: Record<string, string> = { manual: "Manual QA", load: "Performance", storage: "Storage", release: "Release" };
const gib = (value: number) => `${(value / 1024 ** 3).toFixed(1)} GiB`;

export default function OperationsPage() {
  const [data, setData] = useState<Ops | null>(null);
  const [diagnostics, setDiagnostics] = useState<Diagnostics | null>(null);
  const [identity, setIdentity] = useState<Identity | null>(null);
  const [policy, setPolicy] = useState<ReleasePolicy | null>(null);
  const [products, setProducts] = useState<Overview["products"]>([]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [goal, setGoal] = useState<number | null>(null);
  const ready = Boolean(data);
  const canWrite = identity !== null && identity.role !== "viewer";

  const refresh = useCallback(async () => {
    const [ops, health] = await Promise.all([
      companyFetch<Ops>("/api/operations/overview"), companyFetch<Diagnostics>("/api/operations/diagnostics"),
    ]);
    setData(ops); setDiagnostics(health);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      companyFetch<Ops>("/api/operations/overview", { signal: controller.signal }),
      companyFetch<Overview["products"]>("/api/company/products", { signal: controller.signal }),
      companyFetch<Diagnostics>("/api/operations/diagnostics", { signal: controller.signal }),
      companyFetch<Identity>("/api/operations/identity", { signal: controller.signal }),
      companyFetch<ReleasePolicy>("/api/operations/release-policy", { signal: controller.signal }),
    ]).then(([ops, registered, health, account, rollout]) => {
      setData(ops); setProducts(registered); setDiagnostics(health); setIdentity(account); setPolicy(rollout);
    })
      .catch((e: Error) => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!ready) return;
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") void refresh().catch((e: Error) => setError(e.message));
    }, 5000);
    return () => clearInterval(timer);
  }, [ready, refresh]);

  async function submit(action: string, label: string, body?: Record<string, unknown>, company = false) {
    if (!canWrite) return;
    setBusy(label); setError(""); setNotice("");
    try {
      const base = company ? "/api/company" : "/api/operations";
      const result = await companyFetch<{ id: number }>(`${base}/${action}`, {
        method: "POST", body: body ? JSON.stringify(body) : undefined,
      });
      if (company) setGoal(result.id);
      setNotice(`${label} · #${result.id}`);
      if (!company) await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(""); }
  }

  function form(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    return Object.fromEntries(new FormData(event.currentTarget).entries());
  }

  async function savePolicy(body: { auto_promote_enabled: boolean; require_staging_success: boolean; protected_paths: string[] }) {
    setBusy("Saving rollout policy"); setError(""); setNotice("");
    try {
      const saved = await companyFetch<ReleasePolicy>("/api/operations/release-policy", {
        method: "POST", body: JSON.stringify(body),
      });
      setPolicy((prev) => prev ? { ...prev, ...saved } : null);
      setNotice("Rollout policy saved");
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(""); }
  }

  const revision = () => <label>Full Git commit SHA
    <input name="revision" required pattern="[a-f0-9]{40}" maxLength={40} autoCapitalize="none" spellCheck={false} />
  </label>;
  const product = () => <label>Product<select name="product_id" required>
    {!products.length && <option value="">No registered products</option>}
    {products.map((row) => <option value={row.id} key={row.id}>{row.name}</option>)}
  </select></label>;

  return <main className="command">
    <section className="command-heading">
      <div><p className="eyebrow">VERIFY · RELEASE · RECOVER</p><h1>Quality &amp; operations</h1>
        <p className="muted">Record browser evidence, verify a revision on Windows, and supervise releases from the VM.</p></div>
      <button className="secondary" disabled={!data || !!busy} onClick={() => void refresh().catch((e: Error) => setError(e.message))}>Refresh evidence</button>
    </section>
    <section className="pulse" aria-label="Operations readiness">
      <div className="panel"><h2>Control plane</h2><strong data-status={diagnostics?.status === "healthy" ? "done" : diagnostics ? "blocked" : undefined}>
        {diagnostics ? diagnostics.status === "healthy" ? "Healthy" : "Degraded" : "—"}</strong></div>
      <div className="panel"><h2>Staging performance</h2><strong>{data ? data.load_configured ? "Configured" : "Not configured" : "—"}</strong></div>
      <div className="panel"><h2>VM data volume</h2><strong data-status={data?.disk.pressure ? "blocked" : undefined}>{data ? `${data.disk.used_percent}% used` : "—"}</strong></div>
      <div className="panel"><h2>Release requests</h2><strong>{data ? data.release_configured ? "Enabled" : "Disabled" : "—"}</strong></div>
    </section>
    {diagnostics && <section className="panel">
      <div className="section-heading"><h2>Production diagnostics</h2>
        <span className="pill">{diagnostics.production_mode ? "Production mode" : "Development mode"}</span></div>
      {identity && <p className="muted">Signed in as {identity.name} · {identity.role.replaceAll("_", " ")}</p>}
      {diagnostics.alerts.length > 0
        ? <ul>{diagnostics.alerts.map((alert) => <li key={alert}>{alertText[alert] || alert}</li>)}</ul>
        : <p className="muted">No active alerts.</p>}
      {Object.entries(diagnostics.scheduler).map(([name, job]) => <p className="muted" key={name}>
        {name}: last successful tick {job.last_success_at ? new Date(job.last_success_at).toLocaleString() : "not recorded"}
      </p>)}
    </section>}
    {!data && <p className="muted"><Link className="inline-link" href="/">Set the operator token in Mission Control</Link> if the workspace is locked.</p>}
    {error && <p className="err" role="alert">{error}</p>}
    {(busy || notice) && <p className="muted" role="status">{busy ? `${busy}…` : notice}</p>}
    {goal && <p><Link className="inline-link" href={`/?goal=${goal}`}>Open QA goal #{goal} in Mission Control ↗</Link></p>}

    <section className="command-columns">
      <article className="panel"><h2>Manual website checks</h2>
        <p className="muted">Follow the checklist in a browser. Save what you actually observed, including affected routes and devices.</p>
        <form className="goal-form" onSubmit={(event) => {
          const values = form(event);
          void submit("manual", "Manual evidence saved", { ...values, product_id: Number(values.product_id) });
        }}>
          {product()}{revision()}
          <label>Checklist item<select name="check" required>{Object.entries(data?.checks || {}).map(([id, title]) =>
            <option value={id} key={id}>{title}</option>)}</select></label>
          <label>Verdict<select name="verdict"><option value="pass">Pass</option><option value="fail">Fail</option><option value="blocked">Blocked</option></select></label>
          <label className="wide">Observed evidence<textarea name="notes" rows={3} minLength={8} maxLength={4000} required /></label>
          <button disabled={!canWrite || !data || !products.length || !!busy}>Record result</button>
        </form>
      </article>
      <article className="panel"><h2>Automated verification</h2>
        <p className="muted">The Windows worker runs the target’s configured verification suite at the exact published revision.</p>
        <form className="goal-form" onSubmit={(event) => {
          const values = form(event);
          void submit("goals", "Verification queued", { workflow: "quality", product_id: Number(values.product_id),
            revision: values.revision, title: `Website verification · ${String(values.revision).slice(0, 12)}` }, true);
        }}>
          {product()}{revision()}
          <button disabled={!canWrite || !data || !products.length || !!busy}>Queue revision check</button>
        </form>
        <h3>Staging load checks</h3>
        <p className="muted">Read-only checks against a VM-configured health route. Reports successful requests, failures, and p95 header latency.</p>
        <form className="access-form" onSubmit={(event) => void submit("load", "Load check queued", form(event))}>
          <label>Profile<select name="profile">{Object.entries(data?.profiles || {}).map(([id, p]) =>
            <option value={id} key={id}>{id} · {p.requests} requests · {p.workers} workers</option>)}</select></label>
          <button disabled={!canWrite || !data?.load_configured || !!busy}>Run staging check</button>
        </form>
      </article>
    </section>

    <section className="command-columns">
      <article className="panel"><h2>VM storage</h2>
        <p className="muted">{data && `${gib(data.disk.free_bytes)} available · cleanup watermark ${data.disk.watermark_percent}%. `}
          Cleanup touches only expired agent scratch files. Databases, logs, worktrees, images, and volumes are outside its scope.</p>
        <div className="hero-actions">
          <button className="secondary" disabled={!canWrite || !data || !!busy} onClick={() => void submit("cleanup", "Cleanup preview recorded", { preview: true })}>Preview expired cache</button>
          <button disabled={!canWrite || !data?.disk.pressure || !!busy} onClick={() => void submit("cleanup", "Cleanup recorded", { preview: false })}>Clear expired cache</button>
        </div>
      </article>
      <article className="panel"><h2>Manual Cloud Run release</h2>
        <p className="muted">Queue a reviewed revision for the VM host runner. Requests do not move traffic until that runner executes a promotion.</p>
        <form className="goal-form" onSubmit={(event) => void submit("release", "Release queued", form(event))}>
          <label>Environment<select name="environment"><option value="staging">Staging</option>
            {data?.prod_release_enabled && identity?.role === "release_manager" && <option value="prod">Production</option>}</select></label>
          <label>Mode<select name="mode"><option value="stage">Deploy with no traffic</option><option value="promote">Deploy and promote</option></select></label>
          {revision()}
          <button disabled={!canWrite || !data?.release_configured || !!busy}>Queue manual release</button>
        </form>
      </article>
      <article className="panel"><h2>Production rollout policy</h2>
        <p className="muted">
          When a verified cycle passes every test and security gate, it can automatically prepare a
          production request for you — but a release manager must still click Approve once in
          <Link className="inline-link" href="/approvals"> Approvals</Link>; nothing here removes that click.
          A request is only prepared if the change touches none of the protected paths below.
        </p>
        {policy?.require_staging_success && !policy.staging_policy_allows_auto_deploy && <p className="muted">
          Staging auto-deploy itself is off until an operator sets <code>deploy.staging_allowed_without_approval: true</code> in
          <code> agent/policies/safety.yaml</code>{!policy.staging_auto_deploy_configured && " and AUTO_DEPLOY_STAGING=true on the VM"}.
        </p>}
        <form className="goal-form"
          key={policy ? `${policy.auto_promote_enabled}:${policy.require_staging_success}:${policy.protected_paths.join(",")}` : "loading"}
          onSubmit={(event) => {
          const values = form(event);
          void savePolicy({
            auto_promote_enabled: values.auto_promote_enabled === "on",
            require_staging_success: values.require_staging_success === "on",
            protected_paths: String(values.protected_paths || "").split("\n").map((p) => p.trim()).filter(Boolean),
          });
        }}>
          <label className="autopilot-toggle"><input name="auto_promote_enabled" type="checkbox"
            defaultChecked={policy?.auto_promote_enabled}
            disabled={identity?.role !== "release_manager"} />
            <span>Auto-prepare eligible production requests<small>You still approve every one.</small></span></label>
          <label className="autopilot-toggle"><input name="require_staging_success" type="checkbox"
            defaultChecked={policy?.require_staging_success ?? true}
            disabled={identity?.role !== "release_manager"} />
            <span>Require a passing staging deploy first<small>Turn off only if you have no staging environment —
              eligibility is then judged directly from tests and security checks on the commit, with no staging
              step in between. This removes a safety net, not the approval click.</small></span></label>
          <label className="wide">Protected paths (one per line — any change here always stays fully manual)
            <textarea name="protected_paths" rows={4} placeholder={"auth/\nbilling/\npayments/\niam/\ndeploy/\n.github/"}
              defaultValue={policy?.protected_paths.join("\n")} disabled={identity?.role !== "release_manager"} /></label>
          <button disabled={identity?.role !== "release_manager" || !!busy}>Save rollout policy</button>
        </form>
        {policy?.set_by && <p className="muted">Last set by {policy.set_by} · {new Date(policy.updated_at).toLocaleString()}</p>}
      </article>
    </section>
    <section className="panel"><h2>Evidence history</h2>
      {!data?.runs.length && <p className="muted">No operations recorded yet.</p>}
      {data?.runs.map((run) => <details className="report" key={run.id}>
        <summary>#{run.id} · {labels[run.kind] || run.kind} · <span data-status={run.state === "completed" ? "done" : run.state}>{run.state}</span></summary>
        <p className="muted">{new Date(`${run.created_at}${/Z|[+-]\d\d:\d\d$/.test(run.created_at) ? "" : "Z"}`).toLocaleString()}</p>
        <dl>{Object.entries({ ...run.options, ...run.evidence }).map(([key, value]) => <div key={key}>
          <dt className="muted">{key.replaceAll("_", " ")}</dt><dd>{value == null ? "—" : String(value)}</dd>
        </div>)}</dl>
        {run.kind === "release" && run.state === "awaiting_approval" && <div>
          <p className="muted">{run.evidence.requested_by === "autopilot"
            ? "Policy-eligible — any release manager can approve this in Approvals."
            : "Waiting for a different release manager to approve the linked production gate under Approvals."}</p>
          <button className="secondary" disabled={!canWrite || !!busy || identity?.role !== "release_manager"}
            onClick={() => void submit(`release/${run.id}/cancel`, "Production release cancelled")}>Cancel request</button>
        </div>}
        {run.kind === "release" && run.state === "queued" && <div>
          <p>Execute this request on the VM: <code>python3 deploy/cloudrun/run-request.py --id {run.id} --checkout /path/to/reviewed/checkout</code></p>
          <button className="secondary" disabled={!canWrite || !!busy || (run.options.environment === "prod" && identity?.role !== "release_manager")}
            onClick={() => void submit(`release/${run.id}/cancel`, "Queued release cancelled")}>Cancel request</button>
        </div>}
      </details>)}
    </section>
  </main>;
}
