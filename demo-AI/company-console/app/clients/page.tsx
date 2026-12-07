"use client";

import { useEffect, useState } from "react";
import { companyFetch } from "@/lib/api";

type Goal = {
  id: number;
  title: string;
  status: string;
  current_role: string;
  priority: number;
};

type Overview = {
  goals: Goal[];
  products: Array<{ id: number; name: string; status: string }>;
};

const ONBOARDING = [
  {
    cloud: "AWS",
    method: "IAM role + external ID (STS assume-role)",
    notes: "Prefer short-lived credentials; no long-lived keys in git",
  },
  {
    cloud: "Azure",
    method: "Service principal or federated credentials",
    notes: "Confirm the client's tenant boundary and verify the identity before enabling scans",
  },
  {
    cloud: "GCP",
    method: "Workload Identity Federation",
    notes: "No service-account JSON keys when WIF is available",
  },
  {
    cloud: "Kubernetes",
    method: "Least-privilege kubeconfig or cloud identity",
    notes: "Validate read-only cluster access; automatic EKS/AKS/GKE discovery is not wired here",
  },
];

export default function ClientsPage() {
  const [goals, setGoals] = useState<Goal[]>([]);

  useEffect(() => {
    companyFetch<Overview>("/api/company/overview")
      .then((o) =>
        setGoals(
          (o.goals || []).filter(
            (g) =>
              /onboard|client|tenant|sales|gtm|linkedin/i.test(g.title) ||
              g.current_role === "client_success" ||
              g.current_role === "sales",
          ),
        ),
      )
      .catch(() => setGoals([]));
  }, []);

  return (
    <main className="grid">
      <section className="panel" style={{ gridColumn: "1 / -1" }}>
        <h2>Client onboarding</h2>
        <p className="muted">
          Connect cloud accounts once into the Account Hub. Client Success + Sales roles drive
          checklists; engineering closes auth and isolation gaps.
        </p>
        <div className="list" style={{ marginTop: "1rem" }}>
          {ONBOARDING.map((row) => (
            <div key={row.cloud} className="role" style={{ marginBottom: "0.75rem" }}>
              <strong>{row.cloud}</strong>
              <span>{row.method}</span>
              <p className="muted">{row.notes}</p>
            </div>
          ))}
        </div>
      </section>

      <section className="panel" style={{ gridColumn: "1 / -1" }}>
        <h2>Active onboarding / GTM goals</h2>
        {(goals.length === 0 && (
          <p className="muted">Ingest the CloudOps product to seed client + sales goals.</p>
        )) ||
          goals.map((g) => (
            <div key={g.id} className="role" style={{ marginBottom: "0.5rem" }}>
              <strong>{g.title}</strong>
              <span>
                P{g.priority} · {g.status} · role={g.current_role}
              </span>
            </div>
          ))}
      </section>
    </main>
  );
}
