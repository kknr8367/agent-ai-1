"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { companyFetch, OperatorRequestError, type OperatorIdentity } from "@/lib/api";
import OperatorAccess from "../operator-access";
import Credentials from "./credentials";
import Repositories from "./repositories";
import { webLink, workbench, type Command, type Config, type Feedback, type Result, type Selection } from "./workspace";
import "./workbench.css";

function Message({ feedback, section }: { feedback: Feedback | null; section: string }) {
  if (feedback?.section !== section) return null;
  return <p className={feedback.error ? "err" : "muted"} role={feedback.error ? "alert" : "status"}>{feedback.message}</p>;
}

export default function WorkbenchPage() {
  const [epoch, setEpoch] = useState(0);
  const [identity, setIdentity] = useState<OperatorIdentity | null>(null);
  const [config, setConfig] = useState<Config | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    async function open() {
      setLoading(true); setError(""); setIdentity(null); setConfig(null);
      try {
        const account = await companyFetch<OperatorIdentity>("/api/operations/identity", { signal });
        if (signal.aborted) return;
        setIdentity(account);
        if (account.role === "viewer") return;
        const next = await workbench<Config>("config", "GET", undefined, signal);
        if (!signal.aborted) setConfig(next);
      } catch (e) {
        if (!signal.aborted && !(e instanceof OperatorRequestError && e.status === 401)) setError((e as Error).message);
      } finally { if (!signal.aborted) setLoading(false); }
    }
    void open();
    return () => controller.abort();
  }, [epoch]);

  return <main className="command workbench">
    <header className="command-heading"><div><p className="eyebrow">OPERATOR WORKSPACE</p>
      <h1>Evidence workbench</h1>
      <p className="muted">Ask a question about a webpage or repository. See what the model concluded, which sources it used, and which model answered.</p>
    </div></header>
    <OperatorAccess identity={identity} onConnect={() => setEpoch((v) => v + 1)} />
    {loading && <p role="status">Opening your workbench…</p>}
    {identity?.role === "viewer" && <p className="panel">This key is read-only. Sign in with an operator or release-manager key to use integrations.</p>}
    {error && <div className="panel"><p className="err" role="alert">{error}</p>
      <button className="secondary" onClick={() => setEpoch((v) => v + 1)}>Retry connection</button></div>}
    {config && identity && <Workspace config={config} onConfig={setConfig} onStale={(message) => { setConfig(null); setError(message); }} />}
  </main>;
}

function Workspace({ config, onConfig, onStale }: { config: Config; onConfig: (c: Config) => void; onStale: (s: string) => void }) {
  const [goal, setGoal] = useState("");
  const [url, setUrl] = useState("");
  const [selected, setSelected] = useState<Selection[]>([]);
  const [providerIds, setProviderIds] = useState<string[]>([]);
  const [result, setResult] = useState<(Result & { goal: string }) | null>(null);
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const lock = useRef(false);
  const busy = feedback?.pending === true;
  const providers = config.credentials.filter((c) => c.kind === "provider");
  const ready = !!goal.trim() && (selected.length > 0 || !!url.trim()) && providerIds.length > 0;
  const validUrl = !url.trim() || !!webLink(url.trim());
  const command: Command = async (section, action, job) => {
    if (lock.current) return;
    lock.current = true;
    setFeedback({ section, message: action, pending: true });
    try { setFeedback({ section, message: await job() }); }
    catch (e) { setFeedback({ section, message: (e as Error).message, error: true }); }
    finally { lock.current = false; }
  };
  async function refresh() {
    let c: Config;
    try { c = await workbench<Config>("config"); }
    catch (e) {
      onStale(`Change saved, but the latest configuration could not be loaded: ${(e as Error).message}`);
      throw e;
    }
    const ids = new Set(c.credentials.map((item) => item.id));
    const saved = new Set(c.repositories.map((repo) => repo.full_name.toLowerCase()));
    setProviderIds((current) => current.filter((id) => ids.has(id)));
    setSelected((current) => current.filter((r) => r.credential_id ? ids.has(r.credential_id) : saved.has(r.full_name)));
    onConfig(c);
  }
  function run(event: FormEvent) {
    event.preventDefault();
    if (!ready || !validUrl || lock.current) return;
    setResult(null);
    void command("run", "Reading your sources and asking the selected provider(s)…", async () => {
      const answer = await workbench<Result>("run", "POST", {
        goal: goal.trim(), ...(url.trim() ? { url: url.trim() } : {}), repositories: selected, provider_ids: providerIds,
      });
      setResult({ ...answer, goal: goal.trim() });
      return "Answer ready.";
    });
  }

  return <>
    <nav className="dashboard-jumps" aria-label="Workbench sections">
      <a href="#question">Question</a><a href="#repositories">Repositories</a><a href="#providers">Providers &amp; run</a>
      {result && <a href="#answer">Answer</a>}<a href="#vault">Credential vault · {config.credentials.length}</a>
    </nav>
    <section className="panel" id="question"><p className="eyebrow">01 · REQUEST</p>
      <h2 className="dashboard-title">What do you want to learn?</h2>
      <form id="evidence-request" onSubmit={run}>
        <label>Question or goal<textarea required value={goal} onChange={(e) => setGoal(e.target.value)} rows={3}
          maxLength={4000} disabled={busy} placeholder="Summarize the release changes and identify which claims the sources support." /></label>
        <label>Public webpage URL <span className="muted">(optional with a repository)</span>
          <input type="url" value={url} onChange={(e) => setUrl(e.target.value)} disabled={busy} maxLength={2048}
            autoComplete="off" spellCheck={false} placeholder="https://example.com/release-notes" aria-invalid={!validUrl} /></label>
        {!validUrl && <p className="err">Use a public HTTP or HTTPS URL without embedded credentials.</p>}
      </form>
    </section>
    <section className="panel" id="repositories"><p className="eyebrow">02 · SOURCES</p>
      <Repositories config={config} selected={selected} onSelect={setSelected} refresh={refresh} command={command} disabled={busy} />
      <Message feedback={feedback} section="repos" />
    </section>
    <section className="panel" id="providers"><p className="eyebrow">03 · MODEL ACCESS</p>
      <fieldset className="work-field" disabled={busy}><legend className="work-legend">Choose who can read these sources</legend>
        <p>Only the provider credentials you select here may receive your goal and source excerpts, including private repository content. Providers are tried in selection order; each selected fallback may receive the same data.</p>
        <p className="muted">Choose up to eight. Nothing is selected automatically.</p>
        {!providers.length && <p className="dashboard-empty"><a className="inline-link" href="#vault">Save a provider credential</a> to run your first question.</p>}
        {providers.map((c) => {
          const index = providerIds.indexOf(c.id);
          return <label className="work-choice" key={c.id}><input type="checkbox" checked={index >= 0}
            disabled={index < 0 && providerIds.length >= 8}
            onChange={(e) => setProviderIds(e.target.checked ? [...providerIds, c.id] : providerIds.filter((id) => id !== c.id))} />
            <span><strong>{c.label}</strong><small>{c.provider} / {c.model}</small></span>
            {index >= 0 && <span className="pill">#{index + 1}</span>}
          </label>;
        })}
      </fieldset>
      <div className="work-run"><button type="submit" form="evidence-request" disabled={busy || !ready || !validUrl}>Generate answer</button>
        {!ready && <span className="muted">Requires a question, at least one source, and a selected provider.</span>}
      </div>
      <Message feedback={feedback} section="run" />
    </section>
    {result && <section className="panel work-result" id="answer" aria-label="Evidence-based answer">
      <p className="eyebrow">RESULT · {result.provider} / {result.model}</p>
      <h2 className="dashboard-title">{result.goal}</h2><div className="work-output">{result.output}</div>
      <button type="button" className="secondary" onClick={() => {
        const text = `${result.goal}\n\n${result.output}\n\nSources\n${result.sources.map(
          (source, i) => `[${i + 1}] ${source.title}: ${source.url}`).join("\n")}\n\nModel: ${result.provider} / ${result.model}\n`;
        const href = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
        const link = document.createElement("a");
        link.href = href; link.download = "research-result.txt"; link.click();
        window.setTimeout(() => URL.revokeObjectURL(href), 1000);
      }}>Download answer and sources</button>
      <h3>Sources used</h3><ol>{result.sources.map((src, i) => <li key={`${i}:${src.url}`}>
        {webLink(src.url) ? <a className="inline-link" href={webLink(src.url)} target="_blank" rel="noopener noreferrer">{src.title || src.url}</a> : src.title}
        <small>{src.url}</small>
      </li>)}</ol>
    </section>}
    <section className="panel" id="vault"><p className="eyebrow">INTEGRATIONS · PRIVATE TO YOUR OPERATOR</p>
      <Credentials config={config} command={command} refresh={refresh} disabled={busy} />
      <Message feedback={feedback} section="vault" />
    </section>
  </>;
}
