"use client";

import Link from "next/link";
import { useState } from "react";
import type { AgentBlocker, AgentDashboard, AgentEvidence } from "@/lib/api";

const alertLabels: Record<string, string> = {
  worker_offline: "No ready Windows worker", qa_worker_unavailable: "No ready QA worker",
  autopilot_blocked: "Autopilot needs recovery", expired_leases: "Work leases expired",
  release_needs_reconciliation: "Release needs reconciliation", disk_pressure: "Data volume above watermark",
  "scheduler:company": "Company scheduler has not completed a recent tick",
  "scheduler:watchdog": "Recovery watchdog has not completed a recent tick",
};
const workerLabels: Record<string, string> = {
  ready: "Ready", offline: "Offline", dry_run: "Dry run", claude_missing: "Claude Code unavailable",
};
const packetLabels: Record<string, string> = {
  pending: "Awaiting queue", queued: "Queued", claimed: "Worker lease active", done: "Awaiting result processing", expired: "Lease expired", applied: "Result processed",
};
const titleCase = (label: string) => label.replaceAll("_", " ");
const shortTime = (value: string) => new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
const shortDay = (value: string) => new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", timeZone: "UTC" })
  .format(new Date(`${value}T00:00:00Z`));

export function ActivityChart({ data }: { data: AgentDashboard }) {
  const [range, setRange] = useState(7);
  const points = data.series.slice(-range);
  const peak = Math.max(1, ...points.map((point) => point.completed + point.failed));
  const complete = points.reduce((sum, point) => sum + point.completed, 0);
  const failed = points.reduce((sum, point) => sum + point.failed, 0);
  return <section className="panel timeline-panel" aria-label="Agent execution chart">
    <div className="section-heading">
      <div><p className="eyebrow">EXECUTION TELEMETRY</p><h2 className="dashboard-title">Role activity</h2></div>
      <label className="dashboard-select">Activity range
        <select value={range} onChange={(event) => setRange(Number(event.target.value))}>
          <option value={7}>7 days</option><option value={14}>14 days</option><option value={30}>30 days</option>
        </select>
      </label>
    </div>
    <p className="muted">Finished role steps by day (UTC). Today is in progress.</p>
    <div className="chart-legend"><span><i className="chart-complete" />{complete} completed</span><span><i className="chart-failed" />{failed} failed</span></div>
    {complete + failed > 0 ? <>
      <div className="chart-plot" aria-hidden="true">
        <div className="chart-axis"><span>{peak}</span><span>0</span></div>
        <div className="chart-bars">
          {points.map((point) => <div key={point.date} className="chart-column" title={`${shortDay(point.date)}: ${point.completed} completed, ${point.failed} failed`}>
            <span className="chart-failed" style={{ height: `${point.failed / peak * 100}%` }} />
            <span className="chart-complete" style={{ height: `${point.completed / peak * 100}%` }} />
          </div>)}
        </div>
      </div>
      <div className="chart-dates" aria-hidden="true"><span>{shortDay(points[0].date)}</span><span>{shortDay(points.at(-1)!.date)}</span></div>
      <details className="chart-data">
        <summary>View daily counts</summary>
        <ul>{points.map((point) => <li key={point.date}>{shortDay(point.date)}: {point.completed} completed · {point.failed} failed</li>)}</ul>
      </details>
    </> : <p className="dashboard-empty">No role steps finished in this period. Activity appears when a worker result is recorded.</p>}
  </section>;
}

export function AgentHealth({ data }: { data: AgentDashboard }) {
  const health = data.health;
  return <section className="panel status-panel" aria-label="Live agent status">
    <div className="section-heading"><h2 className="dashboard-title">Agent status</h2>
      <span className="pill" data-status={health.status === "healthy" ? "done" : "blocked"}>{health.status}</span></div>
    <dl className="dashboard-facts">
      <div><dt>Profile</dt><dd>{health.production_mode ? "Production mode" : "Development mode"}</dd></div>
      <div><dt>Delivery branch</dt><dd><code>{data.execution_branch}</code></dd></div>
      <div><dt>QA worker</dt><dd>{health.qa_worker_ready ? "Ready" : "Not ready"}</dd></div>
      <div><dt>Autopilot</dt><dd>{health.enabled_autopilots} enabled · {health.blocked_autopilots} blocked</dd></div>
      {Object.entries(health.scheduler).map(([name, job]) => <div key={name}>
        <dt>{titleCase(name)}</dt><dd title={job.last_success_at ? shortTime(job.last_success_at) : undefined}>{job.healthy ? "Healthy" : "Not healthy"}</dd>
      </div>)}
    </dl>
    {!!health.alerts.length && <ul className="dashboard-alerts">
      {health.alerts.map((alert) => <li key={alert}>{alertLabels[alert] || titleCase(alert)}</li>)}
    </ul>}
    <Link className="inline-link" href="/operations">Open operational diagnostics</Link>
  </section>;
}

export function BlockerList({ rows, canRetry, busy, onRetry }: {
  rows: AgentBlocker[]; canRetry?: boolean; busy?: boolean; onRetry?: (id: number) => void;
}) {
  if (!rows.length) return <p className="dashboard-empty">No blocked goals in this view.</p>;
  return <ul className="dashboard-list">
    {rows.map((row) => <li className="blocker-item" key={row.id}>
      <div className="section-heading">
        <h3><a href={`/?goal=${row.id}#goal-report`}>{row.title}</a></h3>
        <span className="pill" data-status="blocked">{row.kind}</span>
      </div>
      <p className="muted">{row.product} · {titleCase(row.role)} · priority {row.priority} · {shortTime(row.updated_at)}</p>
      <p className="blocker-reason">{row.reason}</p>
      <p className="muted"><strong>Suggested next step:</strong> {row.next_step}</p>
      <div className="dashboard-links">
        <a className="inline-link" href={`/?goal=${row.id}#goal-report`}>Open report</a>
        {row.help_url && <Link className="inline-link" href={row.help_url}>Open related settings</Link>}
        {onRetry && <button className="secondary" disabled={!canRetry || busy} onClick={() => onRetry(row.id)}>Retry goal #{row.id}</button>}
      </div>
    </li>)}
  </ul>;
}

export function EvidenceList({ rows, candidates = false }: { rows: AgentEvidence[]; candidates?: boolean }) {
  if (!rows.length) return <p className="dashboard-empty">{candidates ? "No candidate changes have been recorded." : "No role results have been recorded."}</p>;
  return <ul className="dashboard-list">
    {rows.map((row) => <li key={row.id}>
      <div className="section-heading">
        <a className="evidence-link" href={`/?goal=${row.goal_id}#report-${row.id}`}>{row.title}</a>
        <span className="pill" data-status={row.status}>{candidates ?
          ({ published: "Candidate published", no_changes: "No changes", not_published: "Not published" })[row.publication] :
          row.status === "done" ? "Completed" : "Failed"}</span>
      </div>
      <p className="muted">{titleCase(row.role)} · {shortTime(row.updated_at)} {row.revision && <>· <code>{row.revision.slice(0, 12)}</code></>}</p>
      {row.detail && <p className="evidence-detail">{row.detail}</p>}
    </li>)}
  </ul>;
}

export function WorkerList({ data }: { data: AgentDashboard }) {
  return <section className="panel">
    <div className="section-heading"><h2 className="dashboard-title">Windows workers</h2><Link className="inline-link" href="/autopilot">Worker recovery</Link></div>
    <p className="muted">{data.queue.queued} queued · {data.queue.claimed} claimed for company work. {data.health.expired_leases} expired across all bridge queues.</p>
    {!data.workers.length && <p className="dashboard-empty">No Windows worker has checked in. <Link className="inline-link" href="/access">View connection setup</Link></p>}
    <ul className="dashboard-list">{data.workers.map((worker) => <li key={worker.id}>
      <div className="section-heading"><strong>{worker.name}</strong>
        <span className="pill" data-status={worker.state === "ready" ? "done" : "blocked"}>{workerLabels[worker.state] || worker.state}</span></div>
      <p className="muted">Heartbeat {shortTime(worker.heartbeat)} · QA {worker.qa ? "configured" : "off"}</p>
      <p className="muted">Security gates {worker.security_checks?.length ? worker.security_checks.join(", ").replaceAll("_", " ") : "none"} · MCP tools {worker.mcp_servers?.length ? worker.mcp_servers.join(", ") : "off"}</p>
    </li>)}</ul>
  </section>;
}

export function InFlightWork({ data }: { data: AgentDashboard }) {
  return <section className="panel" id="in-flight-work">
    <h2 className="dashboard-title">In-flight work</h2>
    <p className="muted">Current role steps, ordered by goal priority. An active lease indicates ownership, not completion.</p>
    {!data.in_flight.length && <p className="dashboard-empty">No role steps are in flight.</p>}
    <ul className="dashboard-list">{data.in_flight.map((step) => <li key={step.id}>
      <div className="section-heading">
        <a className="evidence-link" href={`/?goal=${step.goal_id}#goal-report`}>{step.title}</a>
        <span className="pill" data-status={step.state === "expired" ? "blocked" : "active"}>{packetLabels[step.state] || step.state}</span>
      </div>
      <p className="muted">{titleCase(step.role)} · {shortTime(step.updated_at)} {step.worker && <>· {step.worker}</>}</p>
    </li>)}</ul>
  </section>;
}
