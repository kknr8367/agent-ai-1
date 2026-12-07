"use client";

import { useCallback, useEffect, useState } from "react";
import { companyFetch } from "@/lib/api";

type Oss = {
  id: number;
  name: string;
  source_url: string;
  local_path: string;
  license_spdx: string;
  product_id: number | null;
};

export default function OssPage() {
  const [rows, setRows] = useState<Oss[]>([]);
  const [url, setUrl] = useState("https://github.com/psf/requests.git");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  const load = useCallback(async () => {
    try {
      setRows(await companyFetch<Oss[]>("/api/company/oss"));
    } catch (e) {
      setErr(String(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function imp() {
    setErr("");
    setMsg("");
    try {
      const res = await companyFetch<{ ok: boolean; license_spdx?: string; local_path?: string; error?: string }>(
        "/api/company/oss/import",
        { method: "POST", body: JSON.stringify({ url }) }
      );
      if (!res.ok) throw new Error(res.error || "import failed");
      setMsg(`Imported → ${res.local_path} (${res.license_spdx})`);
      load();
    } catch (e) {
      setErr(String(e));
    }
  }

  return (
    <main className="grid" style={{ alignItems: "start" }}>
      <section className="panel">
        <h2>Import open source</h2>
        <p className="muted">
          Clones into <code>vendor/oss/</code>, detects SPDX license, writes NOTICE. Respect upstream
          LICENSE files.
        </p>
        <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://github.com/org/repo.git" />
        <button type="button" onClick={imp}>
          Clone & attribute
        </button>
        {msg ? <p className="muted">{msg}</p> : null}
        {err ? <p className="err">{err}</p> : null}
      </section>

      <section className="panel">
        <h2>Vendored packages</h2>
        <table className="table">
          <thead>
            <tr>
              <th>Name</th>
              <th>License</th>
              <th>Path</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((o) => (
              <tr key={o.id}>
                <td>
                  <a href={o.source_url} target="_blank" rel="noreferrer">
                    {o.name}
                  </a>
                </td>
                <td>
                  <span className="pill">{o.license_spdx}</span>
                </td>
                <td>
                  <code>{o.local_path}</code>
                </td>
              </tr>
            ))}
            {!rows.length ? (
              <tr>
                <td colSpan={3} className="muted">
                  No OSS packages yet.
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </section>
    </main>
  );
}
