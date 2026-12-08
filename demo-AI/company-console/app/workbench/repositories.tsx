"use client";

import { useState, type FormEvent } from "react";
import { repositoryName, workbench, type Command, type Config, type Repo, type Selection } from "./workspace";

type Directory = { repos: Repo[]; next_page: number | null };
export default function Repositories({ config, selected, onSelect, command, refresh, disabled }: {
  config: Config; selected: Selection[]; onSelect: (repos: Selection[]) => void; command: Command;
  refresh: () => Promise<void>; disabled: boolean;
}) {
  const [mode, setMode] = useState("saved");
  const [connection, setConnection] = useState("");
  const [listing, setListing] = useState<(Directory & { connection: string; page: number }) | null>(null);
  const github = config.credentials.filter((c) => c.kind === "github");
  const active = github.some((c) => c.id === connection) ? connection : "";
  const directory = active && listing?.connection === active ? listing : null;
  const saved = new Set(config.repositories.map((r) => r.full_name.toLowerCase()));
  const selectedNames = new Set(selected.map((r) => r.full_name));

  function browse(page: number) {
    if (!active) return;
    void command("repos", `Loading GitHub page ${page}…`, async () => {
      const data = await workbench<Directory>(`github/${encodeURIComponent(active)}/repositories?page=${page}`);
      setListing({ ...data, page, connection: active });
      return `Loaded page ${page}.`;
    });
  }
  function supply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const raw = String(new FormData(form).get("repository") || "");
    void command("repos", "Saving repository…", async () => {
      const name = repositoryName(raw);
      await workbench("repositories", "POST", { full_name: name });
      form.reset(); await refresh(); return `Saved ${name}. Select it below to include it in a run.`;
    });
  }
  const rows = mode === "saved" ? config.repositories : directory?.repos || [];

  return <fieldset className="work-field" disabled={disabled}>
    <legend className="work-legend">Repository evidence <span className="muted">· {selected.length}/3 selected</span></legend>
    <p className="muted">Include repository metadata and a README excerpt. Saved names use public access unless you choose a GitHub connection.</p>
    <div className="work-switch" aria-label="Repository library">
      <button type="button" className="secondary" aria-pressed={mode === "saved"} onClick={() => setMode("saved")}>Saved &amp; company repositories</button>
      <button type="button" className="secondary" aria-pressed={mode === "github"} onClick={() => setMode("github")}>Browse GitHub connection</button>
    </div>
    {mode === "saved" ? <form onSubmit={supply} className="access-form">
      <label>Supply a repository<input required name="repository" placeholder="owner/repo or https://github.com/owner/repo" spellCheck={false} /></label>
      <button type="submit" className="secondary">Save repository</button>
    </form> : <div className="access-form">
      <label>GitHub connection<select aria-label="GitHub connection" value={active} onChange={(e) => { setConnection(e.target.value); setListing(null); }}>
        <option value="">Select a connection</option>
        {github.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}
      </select></label>
      <button type="button" className="secondary" disabled={!active} onClick={() => browse(1)}>Load repositories</button>
      {!github.length && <a className="inline-link" href="#vault">Add a GitHub credential</a>}
    </div>}
    <ul className="dashboard-list" aria-label="Available repositories">{rows.map((r) => {
      const name = r.full_name.toLowerCase();
      const chosen = selectedNames.has(name);
      return <li key={name} className="work-row"><div><strong>{r.full_name}</strong>
        <small>{mode === "github" ? r.private ? "Private" : "Public" : r.origin === "company" ? "Company registry" : "Saved by you"}</small></div>
        <div className="dashboard-links">
          <button type="button" className="secondary" disabled={chosen || selected.length >= 3}
            aria-label={`Include ${name}`} onClick={() => onSelect([...selected, {
              full_name: name, ...(mode === "github" ? { credential_id: active } : {}),
            }])}>{chosen ? "Included" : "Include"}</button>
          {mode === "saved" && r.origin !== "company" && <button type="button" className="secondary" aria-label={`Forget ${name}`}
            onClick={() => void command("repos", `Removing ${name}…`, async () => {
              await workbench(`repositories/${name.split("/").map(encodeURIComponent).join("/")}`, "DELETE");
              await refresh(); return `Removed ${name} from your saved names.`;
            })}>Forget</button>}
        </div>
      </li>;
    })}</ul>
    {(!rows.length && (mode === "saved" || directory)) && <p className="muted">No repositories in this list.</p>}
    {mode === "github" && directory && <div className="work-switch">
      <button type="button" className="secondary" disabled={directory.page <= 1} onClick={() => browse(directory.page - 1)}>Previous page</button>
      <span>Page {directory.page}</span>
      <button type="button" className="secondary" disabled={!directory.next_page} onClick={() => directory.next_page && browse(directory.next_page)}>Next page</button>
    </div>}
    {selected.length > 0 && <div className="work-inset"><h3>Included in this run</h3>
      {selected.map((r) => <div key={r.full_name} className="work-row">
        <label>{r.full_name} · access<select aria-label={`Connection for ${r.full_name}`} value={r.credential_id || ""}
          onChange={(e) => onSelect(selected.map((s) => s.full_name !== r.full_name ? s :
            { full_name: r.full_name, ...(e.target.value ? { credential_id: e.target.value } : {}) }))}>
          {saved.has(r.full_name) && <option value="">Public · no token</option>}
          {github.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}
        </select></label>
        <button type="button" className="secondary" aria-label={`Exclude ${r.full_name}`}
          onClick={() => onSelect(selected.filter((s) => s.full_name !== r.full_name))}>Exclude</button>
      </div>)}</div>}
  </fieldset>;
}
