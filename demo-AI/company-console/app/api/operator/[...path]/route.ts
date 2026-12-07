import type { NextRequest } from "next/server";

type Context = { params: Promise<{ path: string[] }> };

const read = /^(?:company\/(?:overview|dashboard|org|products|oss|autopilot|goals\/[1-9]\d*)|bridge\/status|agents\/registry|operations\/(?:overview|diagnostics|identity)|approvals)$/;
const write = /^(?:company\/(?:tick|products\/ingest|autopilot\/[1-9]\d*|goals(?:\/[1-9]\d*\/retry)?|oss\/import)|power\/burst|agents\/adopt\/recommend|operations\/(?:manual|load|cleanup|release(?:\/[1-9]\d*\/cancel)?)|approvals\/[1-9]\d*\/decide)$/;

async function forward(request: NextRequest, { params }: Context) {
  const path = (await params).path.join("/");
  const isRead = request.method === "GET";
  if (!(isRead ? read : write).test(path)) {
    return Response.json({ detail: "Not found" }, { status: 404 });
  }
  const auth = request.headers.get("authorization");
  if (!auth) return Response.json({ detail: "Enter the operator API token." }, { status: 401 });
  const base = process.env.AGENT_URL || "http://127.0.0.1:8080";
  try {
    const target = new URL(`/api/${path}`, base);
    if (path === "company/dashboard") {
      const offset = request.nextUrl.searchParams.get("blocker_offset");
      if (offset !== null) target.searchParams.set("blocker_offset", offset);
    }
    const response = await fetch(target, {
      method: request.method,
      headers: { authorization: auth, "content-type": "application/json" },
      body: isRead ? undefined : await request.text(),
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(isRead ? 5000 : 120000),
    });
    return new Response(response.body, {
      status: response.status,
      headers: {
        "content-type": response.headers.get("content-type") || "application/json",
        "cache-control": "no-store",
      },
    });
  } catch {
    return Response.json({ detail: "The agent API is unreachable or timed out." }, { status: 502 });
  }
}

export { forward as GET, forward as POST };
