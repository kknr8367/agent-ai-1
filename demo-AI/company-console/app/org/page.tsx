"use client";

import { useEffect, useState } from "react";
import { companyFetch } from "@/lib/api";

type Org = {
  company_name?: string;
  roles: Array<{ id: string; title: string; responsibilities?: string[]; next_role?: string }>;
  pipeline_order: string[];
};

export default function OrgPage() {
  const [org, setOrg] = useState<Org | null>(null);

  useEffect(() => {
    companyFetch<Org>("/api/company/org")
      .then(setOrg)
      .catch(() => setOrg(null));
  }, []);

  return (
    <main className="grid">
      <section className="panel" style={{ gridColumn: "1 / -1" }}>
        <h2>Organization</h2>
        <p className="muted">
          Claude Code runs the roles required by each goal. Delivery combines planning, coding,
          QA and release review; onboarding and go-to-market goals use shorter workflows.
        </p>
        <div className="grid" style={{ marginTop: "1rem" }}>
          {(org?.roles || []).map((r) => (
            <div key={r.id} className="role">
              <strong>{r.title}</strong>
              <span>
                `{r.id}` → {r.next_role || "loop"}
              </span>
              <ul className="muted">
                {(r.responsibilities || []).map((x) => (
                  <li key={x}>{x}</li>
                ))}
              </ul>
            </div>
          ))}
        </div>
        <p className="muted" style={{ marginTop: "1rem" }}>
          Pipeline: {(org?.pipeline_order || []).join(" → ")}
        </p>
      </section>
    </main>
  );
}
