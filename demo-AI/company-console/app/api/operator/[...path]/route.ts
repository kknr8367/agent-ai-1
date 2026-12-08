import type { NextRequest } from "next/server";
import { agentBase, fail, fromConsole, operatorCookie, privateHeaders } from "@/lib/operator-proxy";

type Context = { params: Promise<{ path: string[] }> };

const read = /^(?:company\/(?:overview|dashboard|org|products|oss|autopilot|goals\/[1-9]\d*)|bridge\/status|agents\/registry|operations\/(?:overview|diagnostics|identity)|approvals)$/;
const write = /^(?:company\/(?:tick|products\/ingest|autopilot\/[1-9]\d*|goals(?:\/[1-9]\d*\/retry)?|oss\/import)|power\/burst|agents\/adopt\/recommend|operations\/(?:manual|load|cleanup|release(?:\/[1-9]\d*\/cancel)?)|approvals\/[1-9]\d*\/decide)$/;
const workbench: Record<string, RegExp> = {
  GET: /^workbench\/(?:config|github\/[A-Za-z0-9_-]+\/repositories)$/,
  POST: /^workbench\/(?:credentials(?:\/[A-Za-z0-9_-]+\/(?:verify|postgres-check))?|repositories|run)$/,
  DELETE: /^workbench\/(?:credentials\/[A-Za-z0-9_-]+|repositories\/[\w-]+\/[\w.-]+)$/,
};

async function forward(request: NextRequest, { params }: Context) {
  const parts = (await params).path;
  if (parts.some((part) => !/^[\w.-]+$/.test(part) || part === "." || part === "..")) return fail(404, "Not found");
  const path = parts.join("/");
  const isRead = request.method === "GET";
  if (!workbench[request.method]?.test(path) && !(isRead && read.test(path)) &&
      !(request.method === "POST" && write.test(path))) return fail(404, "Not found");
  const cookie = request.cookies.get(operatorCookie)?.value;
  const auth = request.headers.get("authorization") || (cookie && fromConsole(request) ? `Bearer ${cookie}` : "");
  if (!auth) return fail(401, "Sign in with your operator API token.");
  try {
    const target = new URL(`/api/${path}`, agentBase());
    if (path === "company/dashboard") {
      const offset = request.nextUrl.searchParams.get("blocker_offset");
      if (offset !== null) target.searchParams.set("blocker_offset", offset);
    }
    if (path.startsWith("workbench/github/")) {
      const page = request.nextUrl.searchParams.get("page");
      if (page !== null) target.searchParams.set("page", page);
    }
    // Stream to the agent so its authenticated body-size limit also bounds
    // workbench requests made through the console (including chunked uploads).
    const init = {
      method: request.method,
      headers: { authorization: auth, "content-type": "application/json" },
      body: request.method === "POST" ? request.body : undefined, duplex: "half",
      cache: "no-store" as const, redirect: "error" as const,
      signal: AbortSignal.timeout(isRead && !path.startsWith("workbench/github/") ? 5000 : 120000),
    };
    const response = await fetch(target, init);
    return new Response(response.body, {
      status: response.status,
      headers: {
        "content-type": "application/json",
        ...privateHeaders,
      },
    });
  } catch {
    return fail(502, "The agent API is unreachable or timed out.");
  }
}

export { forward as GET, forward as POST, forward as DELETE };
