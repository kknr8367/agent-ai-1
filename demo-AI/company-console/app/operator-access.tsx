"use client";

import { useState, type FormEvent } from "react";
import { setOperatorSession, type OperatorIdentity } from "@/lib/api";

export default function OperatorAccess({ identity, onConnect }: {
  identity: OperatorIdentity | null; onConnect: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const token = String(new FormData(form).get("token") || "").trim();
    if (!token || busy) return;
    form.reset();
    setBusy(true); setError("");
    try { await setOperatorSession(token); onConnect(); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  async function signOut() {
    setBusy(true); setError("");
    try { await setOperatorSession(""); window.location.reload(); }
    catch (e) { setBusy(false); setError((e as Error).message); }
  }

  return <section className="panel" aria-label="Operator access">
    <div className="section-heading"><h2>Operator access</h2>
      {identity && <><span className="muted">{identity.name} · {identity.role.replaceAll("_", " ")}</span>
        <button type="button" className="secondary" disabled={busy} onClick={signOut}>Sign out</button></>}
    </div>
    {!identity && <form className="access-form" onSubmit={submit}>
      <label>Agent API token<input name="token" type="password" autoComplete="off" required /></label>
      <button className="secondary" disabled={busy}>{busy ? "Signing in…" : "Save token"}</button>
    </form>}
    {error && <p className="err" role="alert">{error}</p>}
  </section>;
}
