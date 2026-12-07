"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import Link from "next/link";
import { companyFetch, getToken, listApprovals, storeToken, type AgentDashboard, type GoalReport, type OperatorIdentity, type Overview } from "@/lib/api";
import { ActivityChart, AgentHealth, BlockerList, EvidenceList, InFlightWork, WorkerList } from "./dashboard-panels";

const TRACKS = {
  delivery: "Product delivery",
  onboarding: "Client onboarding",
  go_to_market: "Sales & marketing",
  platform_research: "Research & agent evaluation",
  executive: "CEO & AI management",
  defensive_security: "SOC & defensive review",
  defensive_repair: "Defensive repair & verification",
  quality: "Automated website verification",
  continuous_delivery: "Autopilot delivery",
  legacy: "Existing goal",
};

function trackLabel(track: string) {
  return TRACKS[track as keyof typeof TRACKS] || track;
}

export default function CommandPage() {
  const [data, setData] = useState<Overview | null>(null);
  const [dashboard, setDashboard] = useState<AgentDashboard | null>(null);
  const [identity, setIdentity] = useState<OperatorIdentity | null>(null);
  const [pendingApprovals, setPendingApprovals] = useState<number | null>(null);
  const [token, setToken] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [refreshed, setRefreshed] = useState<Date | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [report, setReport] = useState<GoalReport | null>(null);
  const [reportError, setReportError] = useState("");
  const [filter, setFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [linkedReport, setLinkedReport] = useState("");
  const loading = useRef<AbortController | null>(null);
  const scrolled = useRef(false);
  const canWrite = identity !== null && identity.role !== "viewer";

  const load = useCallback(async () => {
    if (loading.current || !getToken()) return;
    const request = new AbortController();
    loading.current = request;
    try {
      const init = { signal: request.signal };
      const [o, d, account, approvals] = await Promise.all([
        companyFetch<Overview>("/api/company/overview", init),
        companyFetch<AgentDashboard>("/api/company/dashboard", init),
        companyFetch<OperatorIdentity>("/api/operations/identity", init),
        listApprovals(request.signal),
      ]);
      if (request.signal.aborted) return;
      setData(o);
      setDashboard(d);
      setIdentity(account);
      setPendingApprovals(approvals.length);
      setRefreshed(new Date());
      setErr("");
    } catch (e) {
      if (!request.signal.aborted) setErr((e as Error).message);
    } finally {
      if (loading.current === request) loading.current = null;
    }
  }, []);

  useEffect(() => {
    setToken(getToken());
    const goalId = new URLSearchParams(location.search).get("goal");
    if (goalId && /^[1-9]\d{0,14}$/.test(goalId)) setSelected(Number(goalId));
    if (/^#report-\d+$/.test(location.hash) || location.hash === "#goal-report") setLinkedReport(location.hash.slice(1));
    void load();
    const t = setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, 10000);
    return () => { clearInterval(t); loading.current?.abort(); loading.current = null; };
  }, [load]);

  useEffect(() => {
    if (selected === null || !getToken()) {
      setReport(null);
      return;
    }
    const controller = new AbortController();
    setReportError("");
    companyFetch<GoalReport>(`/api/company/goals/${selected}`, { signal: controller.signal })
      .then(setReport)
      .catch((e: Error) => { if (!controller.signal.aborted) setReportError(e.message); });
    return () => controller.abort();
  }, [selected, refreshed]);

  useEffect(() => {
    if (report && linkedReport && !scrolled.current) {
      document.getElementById(linkedReport)?.scrollIntoView({ block: "start" });
      scrolled.current = true;
    }
  }, [report, linkedReport]);

  function saveToken(event: FormEvent) {
    event.preventDefault();
    loading.current?.abort();
    loading.current = null;
    storeToken(token.trim());
    setData(null);
    setDashboard(null);
    setIdentity(null);
    setReport(null);
    setErr("");
    void load();
  }

  async function act(path: string, label: string, body?: Record<string, unknown>) {
    if (!canWrite) return;
    setBusy(label);
    setNotice("");
    setErr("");
    try {
      const result = await companyFetch<{ reason?: string; id?: number }>(path, {
        method: "POST", body: body ? JSON.stringify(body) : undefined,
      });
      setNotice(result.reason || `${label} succeeded.`);
      if (body && result.id) {
        setSelected(result.id);
        setFilter("all");
      }
      await load();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  function createGoal(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void act("/api/company/goals", "Goal creation", {
      product_id: Number(form.get("product")),
      workflow: form.get("workflow"),
      title: String(form.get("title")).trim(),
      description: form.get("description"),
      acceptance: String(form.get("acceptance") || "").split("\n").map((x) => x.trim()).filter(Boolean).slice(0, 30),
    });
  }

  const goals = data?.goals || [];
  const visible = goals.filter((g) => (filter === "all" || g.status === filter) &&
    `${g.title} ${trackLabel(g.workflow)} ${g.current_role.replaceAll("_", " ")}`.toLowerCase().includes(search.trim().toLowerCase()));
  const goal = goals.find((g) => g.id === selected);
  const openReport = report?.id === selected ? report : null;

  return (
    <main className="command">
      <section className="command-heading">
        <div>
          <p className="eyebrow">COMPANY CONTROL PLANE</p>
          <h1>Mission control</h1>
          <p className="muted">Live agent health, delivery activity, and the next action for blocked work.</p>
        </div>
        <div className="hero-actions">
          <button className="secondary" disabled={!data} onClick={() => void load()}>Refresh</button>
          <button className="secondary" disabled={!canWrite || !!busy} onClick={() => void act("/api/company/tick", "Company tick")}>Run company tick</button>
          <a className="dashboard-cta" href="#new-goal" hidden={!canWrite || !data?.products.length}>New goal</a>
        </div>
      </section>

      {dashboard?.governance?.unsupervised_production && (
        <p className="err" role="alert" style={{ fontWeight: 600 }}>
          ⚠ Unsupervised production is ON — the agent approves secrets, IAM and production deploys and ships them with no human review. Disable by unsetting ALLOW_UNSUPERVISED_PRODUCTION.
        </p>
      )}

      <section className="pulse" aria-label="Company status">
        <Link className="panel" href="/approvals" aria-label={`Pending approvals: ${pendingApprovals ?? "unknown"}`}><h2>Pending approvals</h2><strong data-status={pendingApprovals ? "blocked" : undefined}>{pendingApprovals ?? "—"}</strong></Link>
        <div className="panel"><h2>Claude Code bridge</h2><strong data-status={dashboard ? dashboard.health.bridge_ready ? "done" : "blocked" : undefined}>{dashboard ? dashboard.health.bridge_ready ? "Online" : "Offline" : "Unknown"}</strong></div>
        <div className="panel"><h2>Active goals</h2><strong>{dashboard ? dashboard.goals.active ?? 0 : "—"}</strong></div>
        <div className="panel"><h2>Blocked goals</h2><strong data-status={dashboard?.goals.blocked ? "blocked" : undefined}>{dashboard ? dashboard.goals.blocked ?? 0 : "—"}</strong></div>
        <div className="panel"><h2>Completed goals</h2><strong>{dashboard ? dashboard.goals.done ?? 0 : "—"}</strong></div>
        <div className="panel"><h2>Active products</h2><strong>{dashboard?.active_products ?? "—"}</strong></div>
        <div className="panel"><h2>Daily spend</h2><strong data-status={dashboard?.spend && dashboard.spend.today_usd > dashboard.spend.cap_usd ? "blocked" : undefined}>{dashboard?.spend ? `$${dashboard.spend.today_usd.toFixed(2)} / $${dashboard.spend.cap_usd.toFixed(0)}` : "—"}</strong></div>
      </section>

      <details className="panel" open={!data ? true : undefined}>
        <summary>Operator access {identity && <span className="muted">· {identity.name} · {identity.role.replaceAll("_", " ")}</span>}</summary>
        <form className="access-form" onSubmit={saveToken}>
          <label>Agent API token
            <input type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} />
          </label>
          <button className="secondary">Save token</button>
          {data && <button className="secondary" type="button" onClick={() => {
            storeToken("");
            window.location.replace("/");
          }}>Sign out</button>}
        </form>
      </details>
      {(busy || notice) && <p className="muted" role="status">{busy ? `${busy} in progress…` : notice}</p>}
      {err && <p className="err" role="alert">{err}</p>}

      {dashboard && <>
        <nav className="dashboard-jumps" aria-label="Dashboard sections">
          <a href="#telemetry">Activity</a><a href="#goal-queue">Goal queue</a><a href="#attention">Needs attention</a>
          <a href="#in-flight-work">In-flight work</a><a href="#workers">Workers</a><Link href="/recovery">Blockers &amp; fixes</Link>
          <span className="muted">{err ? "Refresh failed · last snapshot" : "Last observed"} {new Date(dashboard.observed_at).toLocaleTimeString()}</span>
        </nav>
        <div className="dashboard-main-grid" id="telemetry"><ActivityChart data={dashboard} /><AgentHealth data={dashboard} /></div>
        <div className="dashboard-main-grid" id="attention">
          <section className="panel">
            <div className="section-heading"><h2 className="dashboard-title">Needs attention</h2><Link className="inline-link" href="/recovery">Open recovery desk</Link></div>
            <BlockerList rows={dashboard.blockers.slice(0, 3)} />
          </section>
          <section className="panel"><h2 className="dashboard-title">Recent role results</h2><EvidenceList rows={dashboard.activity.slice(0, 4)} /></section>
        </div>
      </>}

      <section className="command-columns" id="goal-queue">
        <div className="panel">
          <div className="section-heading">
            <h2>Goal queue</h2>
            <select aria-label="Filter by status" value={filter} onChange={(e) => setFilter(e.target.value)}>
              <option value="all">All statuses</option>
              <option value="active">Active</option>
              <option value="blocked">Blocked</option>
              <option value="done">Done</option>
              <option value="open">Open</option>
            </select>
          </div>
          <label className="muted">Search listed goals<input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Title, workflow, or role" /></label>
          {data && <p className="muted">Showing up to {goals.length} goals ordered by priority. All blocked goals are in <Link className="inline-link" href="/recovery">Blockers &amp; fixes</Link>.</p>}
          {visible.map((row) => (
            <button type="button" className="goal-row" aria-pressed={selected === row.id} key={row.id}
              onClick={() => { if (selected !== row.id) { setReport(null); setSelected(row.id); } }}>
              <span><strong>{row.title}</strong><small>{trackLabel(row.workflow)} · {row.current_role.replaceAll("_", " ")}</small></span>
              <span className="pill" data-status={row.status}>{row.status}</span>
            </button>
          ))}
          {!visible.length && <p className="muted">{data ? "No goals match this view." : "Connect with the operator token to load goals."}</p>}
          {data && !data.products.length && <Link className="inline-link" href="/products">Register the product</Link>}
        </div>
        <div className="panel" id="goal-report" aria-busy={selected !== null && !openReport && !!data && !reportError}>
          <h2>Goal report</h2>
          {selected === null && <p className="muted">Select a goal to view implementation notes, QA evidence and role reports.</p>}
          {(openReport?.blocker ?? goal?.blocker) && <p className="err">{openReport?.blocker ?? goal?.blocker}</p>}
          {(openReport?.status ?? goal?.status) === "blocked" && <button className="secondary" disabled={!canWrite || !!busy}
            onClick={() => void act(`/api/company/goals/${selected}/retry`, "Goal retry")}>Retry blocked goal</button>}
          {reportError && <p className="err">{reportError}</p>}
          {selected !== null && !openReport && !reportError && <p className="muted">{data ? "Loading report…" : "Connect with the operator token to load this report."}</p>}
          {openReport && <>
            <h3>{openReport.title}</h3>
            <p className="muted">{trackLabel(openReport.workflow)} · {openReport.current_role.replaceAll("_", " ")} · {openReport.status}</p>
            {!!openReport.acceptance.length && <ul className="muted">{openReport.acceptance.map((item, index) => <li key={index}>{item}</li>)}</ul>}
            {!openReport.reports.length && <p className="muted">No role has returned work yet.</p>}
            {[...openReport.reports].reverse().map((item, index) => (
              <details key={item.id} id={`report-${item.id}`} className="report" open={index === 0 || linkedReport === `report-${item.id}` ? true : undefined}>
                <summary>{item.role.replaceAll("_", " ")} · <span data-status={item.status}>{item.status}</span></summary>
                {item.revision && <p className="muted">Git revision: <code>{item.revision.slice(0, 12)}</code></p>}
                {item.checks && <ul>{item.checks.map((check) => <li key={check.id}>
                  {check.id.replaceAll("_", " ")} · exit {check.exit_code} · {check.seconds}s
                </li>)}</ul>}
                {item.error && <p className="err">{item.error}</p>}
                {item.report ? <pre>{item.report}</pre> : <p className="muted">No report content yet.</p>}
              </details>
            ))}
          </>}
        </div>
      </section>
      {dashboard && <div className="dashboard-main-grid" id="workers">
        <WorkerList data={dashboard} />
        <InFlightWork data={dashboard} />
      </div>}
      {dashboard && <section className="panel"><h2 className="dashboard-title">Recent candidate changes</h2><EvidenceList rows={dashboard.candidates.slice(0, 4)} candidates /></section>}
      {!!data?.products.length && <section className="panel" id="new-goal">
        <h2>New goal</h2>
        <form className="goal-form" onSubmit={createGoal}>
          <label>Product<select name="product">{data.products.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
          <label>Workflow<select name="workflow">{Object.entries(TRACKS).filter(([id]) => !["legacy", "quality", "continuous_delivery"].includes(id)).map(([id, label]) => <option value={id} key={id}>{label}</option>)}</select></label>
          <label className="wide">Title<input name="title" required maxLength={256} placeholder="What outcome should the agent deliver?" /></label>
          <label>Context<textarea name="description" rows={3} maxLength={16000} /></label>
          <label>Acceptance criteria (one per line)<textarea name="acceptance" rows={3} /></label>
          <div className="hero-actions"><button disabled={!canWrite || !!busy}>Queue goal</button>
            <button type="button" className="secondary" disabled={!canWrite || !!busy} onClick={() => void act("/api/power/burst", "POWER burst")}>Run POWER burst</button></div>
        </form>
        <p><Link className="inline-link" href="/operations">Run automated QA in Quality &amp; operations</Link></p>
      </section>}
    </main>
  );
}
