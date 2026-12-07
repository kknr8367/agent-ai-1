"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { companyFetch, getToken, type AgentDashboard, type OperatorIdentity } from "@/lib/api";
import { AgentHealth, BlockerList, EvidenceList, WorkerList } from "../dashboard-panels";

const PAGE_SIZE = 10;

export default function RecoveryPage() {
  const [data, setData] = useState<AgentDashboard | null>(null);
  const [identity, setIdentity] = useState<OperatorIdentity | null>(null);
  const [offset, setOffset] = useState(0);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const canRetry = identity !== null && identity.role !== "viewer";

  const refresh = useCallback(async (signal?: AbortSignal) => {
    const [health, account] = await Promise.all([
      companyFetch<AgentDashboard>(`/api/company/dashboard?blocker_offset=${offset}`, { signal }),
      companyFetch<OperatorIdentity>("/api/operations/identity", { signal }),
    ]);
    if (signal?.aborted) return;
    if (offset > 0 && !health.blockers.length) {
      setOffset(Math.max(0, Math.floor(((health.goals.blocked || 1) - 1) / PAGE_SIZE) * PAGE_SIZE));
      return;
    }
    setData(health); setIdentity(account); setError("");
  }, [offset]);

  useEffect(() => {
    if (!getToken()) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        if (document.visibilityState === "visible") await refresh(controller.signal);
      } catch (e) {
        if (!controller.signal.aborted) setError((e as Error).message);
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(poll, 10000);
      }
    }
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [refresh]);

  async function retry(id: number) {
    if (!canRetry || busy) return;
    setBusy(true); setError(""); setNotice("");
    try {
      await companyFetch(`/api/company/goals/${id}/retry`, { method: "POST" });
      setNotice(`Goal #${id} is active again. Review the report for the next worker result.`);
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(false); }
  }

  const total = data?.goals.blocked ?? 0;
  return <main className="command">
    <section className="command-heading">
      <div><p className="eyebrow">RECOVERY DESK</p><h1>Blockers &amp; fixes</h1>
        <p className="muted">See what stopped each goal, inspect the evidence, and retry after resolving the blocker.</p></div>
      <div className="hero-actions"><Link className="dashboard-cta" href="/">Mission Control</Link></div>
    </section>
    {error && <p className="err" role="alert">{error}</p>}
    {notice && <p className="muted" role="status">{notice}</p>}
    {!data && <p className="muted"><Link className="inline-link" href="/">Set the operator credential in Mission Control</Link> if the workspace is locked.</p>}
    {data && <>
      <section className="panel" aria-labelledby="blocked-goal-list">
        <div className="section-heading"><h2 className="dashboard-title" id="blocked-goal-list">Blocked goals</h2><span className="pill" data-status={total ? "blocked" : "done"}>{total} blocked</span></div>
        <p className="muted">Ordered by priority, then most recently updated. Suggestions are based on the recorded failure, not a diagnosis of the live system.</p>
        <p className="muted">Last observed {new Date(data.observed_at).toLocaleTimeString()}</p>
        {identity?.role === "viewer" && <p className="muted">Your credential is read-only. An operator can retry a goal.</p>}
        <BlockerList rows={data.blockers} canRetry={canRetry} busy={busy} onRetry={(id) => void retry(id)} />
        {(offset > 0 || total > PAGE_SIZE) && <nav className="dashboard-links" aria-label="Blocker pages">
          <button className="secondary" disabled={offset === 0 || busy} onClick={() => setOffset(offset - PAGE_SIZE)}>Previous</button>
          <span className="muted">{offset + 1}–{Math.min(total, offset + data.blockers.length)} of {total}</span>
          <button className="secondary" disabled={offset + PAGE_SIZE >= total || busy} onClick={() => setOffset(offset + PAGE_SIZE)}>Next</button>
        </nav>}
      </section>
      <div className="dashboard-main-grid">
        <section className="panel"><h2 className="dashboard-title">Recent candidate changes</h2>
          <p className="muted">A published candidate is available for QA. Publication does not mean verification or deployment.</p>
          <EvidenceList rows={data.candidates} candidates />
        </section>
        <AgentHealth data={data} />
      </div>
      <WorkerList data={data} />
    </>}
  </main>;
}
