let sessionReady: Promise<void> | undefined;
let sessionChannel: BroadcastChannel | undefined;

export function listenForSessionChanges(refresh: () => void) {
  if (typeof BroadcastChannel === "undefined") return;
  sessionChannel ??= new BroadcastChannel("operator-session");
  sessionChannel.addEventListener("message", refresh);
  return () => sessionChannel?.removeEventListener("message", refresh);
}

async function changeSession(token: string) {
  if (token && window.isSecureContext === false) {
    throw new Error("Open the console over HTTPS or loopback (localhost) before entering an operator token.");
  }
  const res = await fetch("/api/operator/session", {
    method: token ? "POST" : "DELETE", cache: "no-store", credentials: "same-origin", redirect: "error",
    headers: { "x-operator-console": "1", ...(token ? { authorization: `Bearer ${token}` } : {}) },
  });
  if (!res.ok) throw new Error((await res.json().catch(() => null))?.detail || "Unable to update operator session.");
}

function prepareSession() {
  if (!sessionReady) {
    // Upgrade existing console sessions once. Never write a credential into web storage.
    let legacy = "";
    try {
      legacy = localStorage.getItem("agentToken") || sessionStorage.getItem("agentToken") || "";
      localStorage.removeItem("agentToken");
      sessionStorage.removeItem("agentToken");
    } catch { /* Storage may be disabled; cookie sign-in still works. */ }
    sessionReady = legacy ? changeSession(legacy).catch(() => {}) : Promise.resolve();
  }
  return sessionReady;
}

export function setOperatorSession(token: string) {
  const changing = prepareSession().then(() => changeSession(token));
  sessionReady = changing.catch(() => {});
  return changing.then(() => {
    sessionChannel?.postMessage("changed");
  });
}

export class OperatorRequestError extends Error {
  constructor(message: string, public readonly status: number) { super(message); }
}

export async function companyFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  await prepareSession();
  const headers = new Headers(init.headers);
  headers.set("Content-Type", "application/json");
  headers.set("x-operator-console", "1");
  const res = await fetch(`/api/operator${path.replace(/^\/api(?=\/)/, "")}`, {
    ...init, headers, cache: "no-store", credentials: "same-origin", redirect: "error",
  });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new OperatorRequestError(typeof body?.detail === "string" ? body.detail : `Request failed (${res.status})`, res.status);
  }
  return res.status === 204 ? undefined as T : res.json() as Promise<T>;
}

export type CodeIntelligence = {
  languages: Record<string, number>;
  manifests: string[];
  repo_count?: number | null;
  codegraph: boolean;
};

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
    code?: CodeIntelligence;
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

// Human approval gates. High-stakes kinds always require a human (enforced in the
// backend) and, in the UI, require a release manager to decide.
export const HIGH_STAKES_KINDS = ["secrets", "iam", "deploy_prod", "dangerous_command", "spend_override"] as const;

export type Approval = {
  id: number;
  task_id: number | null;
  kind: string;
  title: string;
  details: string;
  status: string;
  decided_by: string | null;
  decided_at: string | null;
  created_at: string;
};

export function listApprovals(signal?: AbortSignal): Promise<Approval[]> {
  return companyFetch<Approval[]>("/api/approvals", { signal });
}

// Kinds where the agent is asking the human to supply a secret value.
export const SECRET_ENTRY_KINDS = ["secrets", "iam"] as const;

export function decideApproval(
  id: number,
  approved: boolean,
  decidedBy: string,
  note = "",
  secret?: { name: string; value: string },
): Promise<Approval> {
  const body: Record<string, unknown> = { approved, decided_by: decidedBy, note };
  // The value is sent only to the agent (via the operator proxy); it is stored
  // out-of-band server-side and never returned or logged. Never persist it here.
  if (secret && secret.name.trim() && secret.value) {
    body.secret_name = secret.name.trim();
    body.secret_value = secret.value;
  }
  return companyFetch<Approval>(`/api/approvals/${id}/decide`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}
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
  spend?: { today_usd: number; cap_usd: number };
  governance?: {
    auto_approve_low_risk: boolean;
    unattended_mode: boolean;
    high_stakes_require_release_authority: boolean;
  };
  blockers: AgentBlocker[];
  activity: AgentEvidence[];
  candidates: AgentEvidence[];
  in_flight: { id: number; goal_id: number; title: string; role: string; state: string; worker: string | null; updated_at: string }[];
  workers: { id: string; name: string; state: string; qa: boolean; heartbeat: string;
    security_checks?: string[]; mcp_servers?: string[] }[];
};
