"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { companyFetch } from "@/lib/api";

type Policy = {
  product_id: number; product_name: string; enabled: boolean; state: string; mode: string;
  interval_hours: number; objective: string;
  last_goal_id: number | null; last_goal_status: string | null; next_eligible_at: string | null;
};
type Autopilot = { qa_worker_ready: boolean; scheduler_enabled: boolean; products: Policy[] };
type Bridge = {
  sessions: { client_id: string; hostname: string; status: string; last_heartbeat: string;
    claude_version: string | null; qa_enabled: boolean }[];
  queued_packets: number; claimed_packets: number; expired_packets: number;
  recovery_events: { id: number; message: string; exhausted: boolean }[];
};
const captions: Record<string, string> = {
  paused: "Paused", needs_recovery: "Needs recovery", running: "Working", scheduled: "Scheduled", due: "Ready to start",
  waiting_for_delivery: "Waiting for existing delivery", waiting_for_worker: "Waiting for a QA-enabled worker",
  waiting_for_approval: "Waiting for your approval",
  ready: "Ready", offline: "Offline", dry_run: "Dry run", claude_missing: "Claude Code unavailable",
};
const color = (state: string) => ["ready", "due", "scheduled"].includes(state) ? "done"
  : ["needs_recovery", "offline", "claude_missing", "dry_run"].includes(state) ? "blocked" : "active";

export default function AutopilotPage() {
  const [pilot, setPilot] = useState<Autopilot | null>(null);
  const [bridge, setBridge] = useState<Bridge | null>(null);
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const refresh = useCallback(async (signal?: AbortSignal) => {
    const [nextPilot, nextBridge] = await Promise.all([
      companyFetch<Autopilot>("/api/company/autopilot", { signal }),
      companyFetch<Bridge>("/api/bridge/status", { signal }),
    ]);
    setPilot(nextPilot); setBridge(nextBridge); setError("");
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function loop() {
      try {
        if (document.visibilityState === "visible") await refresh(controller.signal);
      } catch (e) {
        if (!controller.signal.aborted) setError((e as Error).message);
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(loop, 10000);
      }
    }
    void loop();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [refresh]);

  async function act(path: string, label: string, body?: Record<string, unknown>) {
    setBusy(label); setError(""); setNotice("");
    try {
      await companyFetch(path, { method: "POST", body: body ? JSON.stringify(body) : undefined });
      await refresh();
      setNotice(label);
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(""); }
  }

  function save(event: FormEvent<HTMLFormElement>, product: Policy) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    void act(`/api/company/autopilot/${product.product_id}`, "Autopilot settings saved", {
      enabled: data.has("enabled"), mode: data.get("mode"),
      interval_hours: Number(data.get("hours")), objective: data.get("objective"),
    });
  }

  return <main className="command">
    <section className="command-heading">
      <div>
        <p className="eyebrow">CONTINUOUS DELIVERY</p><h1>Autopilot &amp; recovery</h1>
        <p className="muted">Set a maintenance objective, track verified candidates, and see how the agent handles worker failures.</p>
      </div>
      <div className="hero-actions">
        <Link className="inline-link" href="/access">Windows connection guide</Link>
        <button className="secondary" disabled={!pilot || !!busy}
          onClick={() => void act("/api/company/tick", "Autopilot checked")}>Check for due work</button>
      </div>
    </section>
    <section className="pulse" aria-label="Autopilot status">
      <div className="panel"><h2>Scheduler</h2><strong>{pilot ? pilot.scheduler_enabled ? "Running" : "Manual ticks" : "—"}</strong></div>
      <div className="panel"><h2>Windows QA</h2><strong data-status={pilot?.qa_worker_ready ? "done" : "blocked"}>{pilot ? pilot.qa_worker_ready ? "Ready" : "Not ready" : "—"}</strong></div>
      <div className="panel"><h2>Queued / claimed</h2><strong>{bridge ? `${bridge.queued_packets} / ${bridge.claimed_packets}` : "—"}</strong></div>
      <div className="panel"><h2>Expired leases</h2><strong data-status={bridge?.expired_packets ? "blocked" : undefined}>{bridge?.expired_packets ?? "—"}</strong></div>
    </section>
    {!pilot && <p className="muted"><Link className="inline-link" href="/">Set the operator token in Mission Control</Link> to inspect schedules.</p>}
    {error && <p className="err" role="alert">{error}</p>}
    {(busy || notice) && <p className="muted" role="status">{busy ? `${busy}…` : notice}</p>}
    {pilot && !pilot.products.length && <section className="panel"><h2>Start with a registered product</h2>
      <Link className="inline-link" href="/products">Register the CloudOps checkout</Link></section>}
    {pilot?.products.map((policy) => <section className="panel" key={policy.product_id}>
      <div className="section-heading"><h2>{policy.product_name}</h2><span className="pill" data-status={color(policy.state)}>{captions[policy.state] || policy.state}</span></div>
      <p className="muted">Each run plans one change, publishes a candidate to the delivery branch, tests that revision, and produces QC and rollout reports. Autopilot does not promote releases.</p>
      {policy.last_goal_id && <p><Link className="inline-link" href={`/?goal=${policy.last_goal_id}`}>Open run #{policy.last_goal_id} · {policy.last_goal_status}</Link></p>}
      {policy.state === "needs_recovery" && <p className="err">Review and retry the blocked run before another cycle starts.</p>}
      {policy.next_eligible_at && <p className="muted">Earliest next cycle: {new Date(policy.next_eligible_at).toLocaleString()}</p>}
      <form className="goal-form" key={`${policy.enabled}:${policy.mode}:${policy.interval_hours}:${policy.objective}`} onSubmit={(event) => save(event, policy)}>
        <label>Cycle type<select name="mode" defaultValue={policy.mode}>
          <option value="maintenance">Maintenance (one small improvement per cycle)</option>
          <option value="security_audit">Security &amp; completeness audit (find and fix gaps, up to 5 rounds per cycle)</option>
        </select></label>
        <label className="wide">Maintenance objective<textarea name="objective" rows={3} maxLength={2000}
          defaultValue={policy.objective} placeholder="Example: Improve onboarding validation and empty states without changing provider permissions." /></label>
        <label>Minimum hours between cycles<input name="hours" type="number" min={1} max={168} defaultValue={policy.interval_hours} required /></label>
        <label className="autopilot-toggle"><input name="enabled" type="checkbox" defaultChecked={policy.enabled} />
          <span>Schedule future cycles<small>Pausing leaves the current run active.</small></span></label>
        <button disabled={!!busy}>Save Autopilot settings</button>
      </form>
    </section>)}
    <section className="command-columns">
      <article className="panel"><h2>Worker health</h2>
        {!bridge?.sessions.length && <p className="muted">No Windows worker has checked in.</p>}
        {bridge?.sessions.map((worker) => <div className="goal-row" key={worker.client_id}>
          <span><strong>{worker.hostname || worker.client_id}</strong><small>Heartbeat {new Date(worker.last_heartbeat).toLocaleString()} · QA {worker.qa_enabled ? "configured" : "off"}</small>
            {worker.claude_version && <small>{worker.claude_version}</small>}</span>
          <span className="pill" data-status={color(worker.status)}>{captions[worker.status] || worker.status}</span>
        </div>)}
      </article>
      <article className="panel"><h2>Recovery history</h2>
        <p className="muted">Interrupted Windows work is requeued within its recovery budget. Exhausted work remains visible for diagnosis.</p>
        {!bridge?.recovery_events.length && <p className="muted">No lease recovery events recorded.</p>}
        <ul>{bridge?.recovery_events.map((event) => <li key={event.id} data-status={event.exhausted ? "blocked" : "active"}>{event.message}</li>)}</ul>
      </article>
    </section>
  </main>;
}
