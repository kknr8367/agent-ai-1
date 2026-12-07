"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import {
  companyFetch,
  decideApproval,
  getToken,
  HIGH_STAKES_KINDS,
  listApprovals,
  type AgentDashboard,
  type Approval,
  type OperatorIdentity,
} from "@/lib/api";

function isHighStakes(kind: string): boolean {
  return (HIGH_STAKES_KINDS as readonly string[]).includes(kind);
}

export default function ApprovalsPage() {
  const [rows, setRows] = useState<Approval[] | null>(null);
  const [identity, setIdentity] = useState<OperatorIdentity | null>(null);
  const [unsupervised, setUnsupervised] = useState(false);
  const [busy, setBusy] = useState<number | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const refresh = useCallback(async (signal?: AbortSignal) => {
    const [pending, account, dash] = await Promise.all([
      listApprovals(signal),
      companyFetch<OperatorIdentity>("/api/operations/identity", { signal }),
      companyFetch<AgentDashboard>("/api/company/dashboard", { signal }),
    ]);
    if (signal?.aborted) return;
    setRows(pending);
    setIdentity(account);
    setUnsupervised(Boolean(dash.governance?.unsupervised_production));
    setError("");
  }, []);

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

  // A viewer can never decide. High-stakes kinds (secrets/IAM/prod deploy) require a
  // release manager; everything else may be decided by an operator.
  function canDecide(kind: string): boolean {
    if (!identity || identity.role === "viewer") return false;
    if (isHighStakes(kind)) return identity.role === "release_manager";
    return true;
  }

  async function decide(row: Approval, approved: boolean) {
    if (busy !== null || !canDecide(row.kind)) return;
    setBusy(row.id); setError(""); setNotice("");
    try {
      await decideApproval(row.id, approved, identity?.name || "operator");
      setNotice(`Approval #${row.id} ${approved ? "approved" : "rejected"}.`);
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(null); }
  }

  const count = rows?.length ?? 0;
  return <main className="command">
    <section className="command-heading">
      <div>
        <p className="eyebrow">HUMAN-IN-THE-LOOP</p>
        <h1>Approvals</h1>
        <p className="muted">
          The agent pauses here for decisions that change production. Secrets, IAM and production
          deploys always require a human — even in unattended mode — and a release manager to approve.
          With low-risk autopilot enabled, routine gates clear automatically and only high-stakes
          decisions reach this queue.
        </p>
      </div>
      <div className="hero-actions"><Link className="dashboard-cta" href="/">Mission Control</Link></div>
    </section>

    {unsupervised && <p className="err" role="alert" style={{ fontWeight: 600 }}>
      ⚠ Unsupervised production is ON — the agent is approving secrets, IAM and production deploys itself. This queue will usually be empty. Unset ALLOW_UNSUPERVISED_PRODUCTION to restore human review.
    </p>}
    {error && <p className="err" role="alert">{error}</p>}
    {notice && <p className="muted" role="status">{notice}</p>}
    {!rows && <p className="muted"><Link className="inline-link" href="/">Set the operator credential in Mission Control</Link> to load approvals.</p>}

    {rows && <section className="panel" aria-labelledby="pending-approvals">
      <div className="section-heading">
        <h2 className="dashboard-title" id="pending-approvals">Pending approvals</h2>
        <span className="pill" data-status={count ? "blocked" : "done"}>{count} pending</span>
      </div>
      {identity?.role === "viewer" && <p className="muted">Your credential is read-only. An operator or release manager can decide.</p>}
      {!count && <p className="muted">Nothing is waiting on you. The agent proceeds on its own for low-risk work.</p>}
      <ul className="approval-list">
        {rows.map((row) => {
          const allowed = canDecide(row.kind);
          const highStakes = isHighStakes(row.kind);
          return <li className="approval-item" key={row.id}>
            <div className="section-heading">
              <strong>{row.title}</strong>
              <span className="pill" data-status={highStakes ? "blocked" : undefined}>{row.kind.replaceAll("_", " ")}</span>
            </div>
            {row.details && <p className="blocker-reason">{row.details}</p>}
            <p className="muted">
              Requested {new Date(row.created_at).toLocaleString()}
              {row.task_id ? ` · task #${row.task_id}` : ""}
              {highStakes ? " · requires a release manager" : ""}
            </p>
            <div className="hero-actions">
              <button disabled={!allowed || busy !== null} onClick={() => void decide(row, true)}>Approve #{row.id}</button>
              <button className="secondary" disabled={!allowed || busy !== null} onClick={() => void decide(row, false)}>Reject</button>
              {!allowed && identity && identity.role !== "viewer" && highStakes &&
                <span className="muted">Only a release manager can decide this.</span>}
            </div>
          </li>;
        })}
      </ul>
    </section>}
  </main>;
}
