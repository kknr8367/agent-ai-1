export function getToken(): string {
  if (typeof window === "undefined") return "";
  return sessionStorage.getItem("agentToken") || "";
}

export function storeToken(token: string): void {
  localStorage.removeItem("agentToken"); // Remove credentials saved by old releases.
  if (token) sessionStorage.setItem("agentToken", token);
  else sessionStorage.removeItem("agentToken");
}

export async function companyFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getToken();
  const headers: HeadersInit = {
    "Content-Type": "application/json",
    ...(init.headers || {}),
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
  const res = await fetch(`/api/operator${path.replace(/^\/api(?=\/)/, "")}`, {
    ...init, headers, cache: "no-store",
  });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : `Request failed (${res.status})`);
  }
  return res.json() as Promise<T>;
}

export type Overview = {
  company: string;
  tagline: string;
  bridge_online: boolean;
  roles: Array<{ id: string; title: string; responsibilities?: string[] }>;
  pipeline_order: string[];
  products: Array<{
    id: number;
    name: string;
    slug: string;
    root_path: string;
    status: string;
    git_url: string;
  }>;
  goals: Array<{
    id: number;
    product_id: number;
    title: string;
    status: string;
    current_role: string;
    priority: number;
    workflow: string;
    blocker?: string | null;
  }>;
  work_items: Array<{
    id: number;
    product_id: number;
    goal_id: number | null;
    role: string;
    title: string;
    status: string;
  }>;
};

export type GoalReport = {
  id: number;
  title: string;
  status: string;
  blocker?: string | null;
  current_role: string;
  workflow: string;
  acceptance: string[];
  reports: Array<{
    id: number;
    role: string;
    status: string;
    report: string;
    error?: string | null;
    revision?: string | null;
    checks?: { id: string; seconds: number; exit_code: number }[] | null;
  }>;
};

export type OperatorIdentity = { name: string; role: "viewer" | "operator" | "release_manager" };
export type AgentBlocker = {
  id: number; title: string; product: string; role: string; priority: number;
  reason: string; kind: string; next_step: string; help_url: string; updated_at: string;
};
export type AgentEvidence = {
  id: number; goal_id: number; title: string; role: string; status: "done" | "failed";
  revision: string | null; publication: "published" | "no_changes" | "not_published"; detail: string; updated_at: string;
};
export type AgentDashboard = {
  observed_at: string;
  execution_branch: string;
  active_products: number;
  health: {
    status: "healthy" | "degraded"; production_mode: boolean; bridge_ready: boolean; qa_worker_ready: boolean;
    enabled_autopilots: number; blocked_autopilots: number; expired_leases: number; alerts: string[];
    scheduler: Record<string, { healthy: boolean; last_success_at: string | null }>;
  };
  goals: Record<string, number>;
  queue: { queued: number; claimed: number };
  series: { date: string; completed: number; failed: number }[];
  blockers: AgentBlocker[];
  activity: AgentEvidence[];
  candidates: AgentEvidence[];
  in_flight: { id: number; goal_id: number; title: string; role: string; state: string; worker: string | null; updated_at: string }[];
  workers: { id: string; name: string; state: string; qa: boolean; heartbeat: string }[];
};
