"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import { companyFetch, type GoalReport, type Overview } from "@/lib/api";

export default function GrowthPage() {
  const [data, setData] = useState<Overview | null>(null);
  const [report, setReport] = useState<GoalReport | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  async function load() {
    try { setData(await companyFetch<Overview>("/api/company/overview")); setError(""); }
    catch (e) { setError((e as Error).message); }
  }
  useEffect(() => { void load(); }, []);
  const goals = data?.goals.filter((goal) => goal.workflow === "go_to_market") || [];
  const draft = report?.reports.findLast((artifact) => artifact.role === "sales" && artifact.status === "done");

  async function open(id: number) {
    setError(""); setNotice(""); setBusy(true);
    try { setReport(await companyFetch<GoalReport>(`/api/company/goals/${id}`)); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  function queue(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    setBusy(true); setError(""); setNotice("");
    void (async () => {
      try {
        const goal = await companyFetch<{ id: number }>("/api/company/goals", {
          method: "POST",
          body: JSON.stringify({
            product_id: Number(values.get("product")), workflow: "go_to_market",
            title: String(values.get("title")).trim(), description: String(values.get("brief")),
            acceptance: ["Draft a LinkedIn post and a sales message", "Use supported product claims and list unknowns"],
          }),
        });
        form.reset();
        await load();
        await open(goal.id);
        setNotice("Draft request queued. The Windows worker will prepare the brief.");
      } catch (e) { setError((e as Error).message); }
      finally { setBusy(false); }
    })();
  }

  return <main className="command">
    <section className="command-heading">
      <div><p className="eyebrow">GO-TO-MARKET STUDIO</p><h1>Sales & LinkedIn</h1>
      <p className="muted">Turn a product update into an evidence-based sales brief and LinkedIn draft. This workspace never posts externally.</p></div>
    </section>
    {error && <p className="err" role="alert">{error} <Link className="inline-link" href="/">Operator access</Link></p>}
    {notice && <p className="muted" role="status">{notice}</p>}
    <div className="command-columns">
      <section className="panel">
        <h2>Campaign queue</h2>
        <button className="secondary" disabled={busy} onClick={() => void load()}>Refresh queue</button>
        {!goals.length && <p className="muted">No sales requests yet.</p>}
        {goals.map((goal) => <button className="goal-row" key={goal.id} disabled={busy} aria-pressed={report?.id === goal.id} onClick={() => void open(goal.id)}>
          <strong>{goal.title}</strong><span className="pill" data-status={goal.status}>{goal.status}</span>
        </button>)}
      </section>
      <section className="panel">
        <h2>Draft workspace</h2>
        {report ? <><h3>{report.title}</h3>
          {draft ? <>
            <div className="report"><pre>{draft.report}</pre></div>
            <button disabled={busy} onClick={() => void navigator.clipboard.writeText(draft.report)
              .then(() => setNotice("Draft copied.")).catch(() => setError("Clipboard unavailable. Select and copy the draft text."))}>
              Copy draft
            </button>
          </> : <p className="muted">No completed sales draft yet. Current status: {report.status}.</p>}
        </> : <p className="muted">Select a campaign to read its draft.</p>}
      </section>
    </div>
    {!!data?.products.length && <section className="panel"><h2>Request a new draft</h2>
      <form className="goal-form" onSubmit={queue}>
        <label>Product<select name="product">{data.products.map((p) => <option value={p.id} key={p.id}>{p.name}</option>)}</select></label>
        <label>Campaign title<input name="title" required maxLength={256} placeholder="Inventory release update" /></label>
        <label className="wide">Audience, message and sources<textarea name="brief" rows={4} maxLength={16000} required /></label>
        <button disabled={busy}>Queue draft</button>
      </form>
    </section>}
  </main>;
}
