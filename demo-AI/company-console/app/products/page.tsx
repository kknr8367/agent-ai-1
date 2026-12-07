"use client";

import { useCallback, useEffect, useState } from "react";
import { companyFetch, type CodeIntelligence } from "@/lib/api";

type Product = {
  id: number;
  name: string;
  slug: string;
  root_path: string;
  status: string;
  git_url: string;
  description?: string;
  code?: CodeIntelligence;
};

function topLanguages(code?: CodeIntelligence): string {
  const langs = code?.languages ?? {};
  const entries = Object.entries(langs).sort((a, b) => b[1] - a[1]).slice(0, 3);
  return entries.map(([name, count]) => `${name} · ${count}`).join(", ");
}

export default function ProductsPage() {
  const [products, setProducts] = useState<Product[]>([]);
  const [name, setName] = useState("CloudOps Platform");
  const [root, setRoot] = useState("product");
  const [git, setGit] = useState("");
  const [vision, setVision] = useState(
    "Build and continuously harden a production multi-cloud Security + FinOps + Kubernetes platform."
  );
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  const load = useCallback(async () => {
    try {
      setProducts(await companyFetch<Product[]>("/api/company/products"));
    } catch (e) {
      setErr(String(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function ingest() {
    setErr("");
    setMsg("");
    try {
      const res = await companyFetch<{ id: number; slug: string }>("/api/company/products/ingest", {
        method: "POST",
        body: JSON.stringify({
          name,
          root_path: root,
          git_url: git,
          vision,
        }),
      });
      setMsg(`Ingested product #${res.id} (${res.slug}). Company loop will manage it.`);
      load();
    } catch (e) {
      setErr(String(e));
    }
  }

  return (
    <main className="grid" style={{ alignItems: "start" }}>
      <section className="panel">
        <h2>Hand over a product (once)</h2>
        <p className="muted">
          Register the CloudOps codebase that the Windows bridge has checked out. Registration
          creates initial goals; use Mission Control to queue more or review the results.
        </p>
        <label className="muted">Name</label>
        <input value={name} onChange={(e) => setName(e.target.value)} />
        <label className="muted">Root path (relative to repo or absolute)</label>
        <input value={root} onChange={(e) => setRoot(e.target.value)} />
        <label className="muted">Git URL (optional)</label>
        <input value={git} onChange={(e) => setGit(e.target.value)} />
        <label className="muted">CEO vision</label>
        <textarea rows={4} value={vision} onChange={(e) => setVision(e.target.value)} />
        <button type="button" onClick={ingest}>
          Ingest & activate company
        </button>
        {msg ? <p className="muted">{msg}</p> : null}
        {err ? <p className="err">{err}</p> : null}
      </section>

      <section className="panel">
        <h2>Managed products</h2>
        <table className="table">
          <thead>
            <tr>
              <th>Name</th>
              <th>Path</th>
              <th>Status</th>
              <th>Code intelligence</th>
            </tr>
          </thead>
          <tbody>
            {products.map((p) => (
              <tr key={p.id}>
                <td>
                  {p.name}
                  <div className="muted">{p.slug}</div>
                </td>
                <td>
                  <code>{p.root_path}</code>
                </td>
                <td>
                  <span className="pill">{p.status}</span>
                </td>
                <td>
                  {p.code ? (
                    <>
                      <div>{topLanguages(p.code) || <span className="muted">No source detected</span>}</div>
                      <div className="muted">
                        {typeof p.code.repo_count === "number" ? `${p.code.repo_count} repo(s)` : "—"}
                        {p.code.manifests.length ? ` · ${p.code.manifests.length} manifest(s)` : ""}
                        {" · "}
                        <span className="pill" data-status={p.code.codegraph ? "done" : undefined}>
                          {p.code.codegraph ? "CodeGraph indexed" : "No CodeGraph index"}
                        </span>
                      </div>
                    </>
                  ) : (
                    <span className="muted">Not indexed yet</span>
                  )}
                </td>
              </tr>
            ))}
            {!products.length ? (
              <tr>
                <td colSpan={4} className="muted">
                  No products yet.
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </section>
    </main>
  );
}
