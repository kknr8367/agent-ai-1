"use client";

import { useState, type FormEvent } from "react";
import { kinds, workbench, type Command, type Config, type Kind } from "./workspace";

export default function Credentials({ config, command, refresh, disabled }: {
  config: Config; command: Command; refresh: () => Promise<void>; disabled: boolean;
}) {
  const [kind, setKind] = useState<Kind>("provider");
  const [provider, setProvider] = useState("");
  const actualProvider = provider || Object.keys(config.providers)[0] || "";

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const label = String(data.get("label") || "").trim();
    const secret = form.elements.namedItem("value") as HTMLInputElement;
    const value = secret.value;
    secret.value = "";
    void command("vault", "Saving credential…", async () => {
      await workbench("credentials", "POST", { label, kind, value, ...(kind === "provider" ? {
        provider: actualProvider, model: String(data.get("model") || "").trim() || config.providers[actualProvider],
      } : {}) });
      form.reset(); setKind("provider"); setProvider("");
      await refresh();
      return `Saved ${label}.`;
    });
  }

  return <fieldset className="work-field" disabled={disabled}>
    <legend className="work-legend">Manage credentials</legend>
    <p className="muted">Values are encrypted on the agent and never displayed here. Passwords, database credentials and other API keys are not sent to models.
      {config.postgres_target ? <> You can test a password or database URI against the configured PostgreSQL target: <strong>{config.postgres_target}</strong>.</> : " No database check target is configured; these values are stored only."}</p>
    <form className="goal-form" onSubmit={save} autoComplete="off">
      <label>Credential label<input name="label" required maxLength={80} placeholder="e.g. Research account" /></label>
      <label>Credential type<select value={kind} onChange={(e) => setKind(e.target.value as Kind)}>
        {Object.entries(kinds).map(([id, name]) => <option value={id} key={id}>{name}</option>)}
      </select></label>
      {kind === "provider" && <>
        <label>Provider<select aria-label="Provider" value={actualProvider} onChange={(e) => setProvider(e.target.value)} required>
          {Object.keys(config.providers).map((id) => <option key={id}>{id}</option>)}
        </select></label>
        <label>Model <span className="muted">(optional override)</span>
          <input key={actualProvider} name="model" maxLength={128} placeholder={config.providers[actualProvider]} spellCheck={false} />
        </label>
      </>}
      <label className="wide">Secret value<input type="password" name="value" required maxLength={8192} autoComplete="new-password" spellCheck={false} /></label>
      <button>Save encrypted credential</button>
    </form>
    <ul className="dashboard-list" aria-label="Saved credentials">
      {config.credentials.map((item) => <li key={item.id} className="work-row">
        <div><strong>{item.label}</strong><small>{kinds[item.kind]}{item.kind === "provider" && ` · ${item.provider} / ${item.model}`}</small></div>
        <div className="dashboard-links">
          {item.kind === "provider" && <button className="secondary" type="button" aria-label={`Verify ${item.label}`} onClick={() =>
            void command("vault", `Verifying ${item.label}…`, async () => {
              await workbench(`credentials/${encodeURIComponent(item.id)}/verify`, "POST");
              return `Verified ${item.label} with ${item.provider} / ${item.model}.`;
            })}>Verify</button>}
          {config.postgres_target && (item.kind === "database" || item.kind === "password") &&
            <button type="button" className="secondary" onClick={() => {
              const target = config.postgres_target;
              if (!window.confirm(`Use "${item.label}" for a read-only connection check at ${target}?`)) return;
              void command("vault", "Checking the configured PostgreSQL target…", async () => {
                await workbench(`credentials/${encodeURIComponent(item.id)}/postgres-check`, "POST", { target });
                return `Verified read-only SELECT 1 at ${target}.`;
              });
            }}>Test database connection</button>}
          <button className="secondary" type="button" aria-label={`Delete ${item.label}`} onClick={() => {
            if (window.confirm(`Delete "${item.label}" from your vault?`))
              void command("vault", `Deleting ${item.label}…`, async () => {
                await workbench(`credentials/${encodeURIComponent(item.id)}`, "DELETE");
                await refresh(); return `Deleted ${item.label}.`;
              });
          }}>Delete</button>
        </div>
      </li>)}
    </ul>
  </fieldset>;
}
