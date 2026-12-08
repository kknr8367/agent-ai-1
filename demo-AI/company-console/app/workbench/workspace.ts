import { companyFetch } from "@/lib/api";

export const kinds = {
  provider: "Model provider", github: "GitHub connection", password: "Password",
  database: "Database credential", api_key: "Other API key",
};
export type Kind = keyof typeof kinds;
export type Credential = { id: string; label: string; kind: Kind; provider?: string; model?: string };
export type Repo = { full_name: string; url: string; origin?: "company" | "saved"; private?: boolean };
export type Selection = { full_name: string; credential_id?: string };
export type Config = { providers: Record<string, string>; credentials: Credential[]; repositories: Repo[]; postgres_target?: string | null };
export type Result = { output: string; provider: string; model: string; sources: { title: string; url: string }[] };

export function workbench<T>(path: string, method = "GET", data?: unknown, signal?: AbortSignal) {
  return companyFetch<T>(`/api/workbench/${path}`, { method, signal, body: data === undefined ? undefined : JSON.stringify(data) });
}

export function webLink(value: string) {
  try {
    const url = new URL(value);
    if (["https:", "http:"].includes(url.protocol) && !url.username && !url.password) return url.href;
  } catch { /* Render a plain source label instead. */ }
}

export function repositoryName(value: string) {
  let name = value.trim();
  if (name.startsWith("https://")) {
    const url = new URL(name);
    if (url.origin !== "https://github.com" || url.username || url.password || url.search || url.hash)
      throw new Error("Enter a GitHub repository URL or owner/repository.");
    name = url.pathname.slice(1).replace(/\/$/, "").replace(/\.git$/, "");
  }
  if (!/^[a-z0-9](?:[a-z0-9_-]{0,37}[a-z0-9])?\/[a-z0-9._-]{1,100}$/i.test(name) || /\/\.{1,2}$/.test(name))
    throw new Error("Enter a GitHub repository URL or owner/repository.");
  return name.toLowerCase();
}

export type Command = (section: string, action: string, job: () => Promise<string>) => Promise<void>;
export type Feedback = { section: string; message: string; pending?: boolean; error?: boolean };
