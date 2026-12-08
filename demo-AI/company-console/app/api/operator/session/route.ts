import { NextResponse, type NextRequest } from "next/server";
import { agentBase, cookieOptions, fail, fromConsole, operatorCookie, privateHeaders } from "@/lib/operator-proxy";

export async function POST(request: NextRequest) {
  if (!fromConsole(request)) return fail(403, "Use the operator console to sign in.");
  const auth = request.headers.get("authorization") || "";
  const match = /^Bearer ([^\s]{1,2048})$/i.exec(auth);
  if (!match) return fail(401, "Enter the operator API token.");
  try {
    const identity = await fetch(new URL("/api/operations/identity", agentBase()), {
      headers: { authorization: auth }, redirect: "error", cache: "no-store", signal: AbortSignal.timeout(10000),
    });
    if (!identity.ok) return fail(identity.status, identity.status === 401 || identity.status === 403
      ? "The agent did not accept this operator token." : "The agent could not verify your token.");
    const response = new NextResponse(null, { status: 204, headers: privateHeaders });
    response.cookies.set(operatorCookie, match[1], cookieOptions(request));
    return response;
  } catch {
    return fail(502, "The agent API is unreachable or timed out.");
  }
}

export async function DELETE(request: NextRequest) {
  if (!fromConsole(request)) return fail(403, "Use the operator console to sign out.");
  const response = new NextResponse(null, { status: 204, headers: privateHeaders });
  response.cookies.set(operatorCookie, "", { ...cookieOptions(request), maxAge: 0 });
  return response;
}
