import type { NextRequest } from "next/server";

export const agentBase = () => process.env.AGENT_URL || "http://127.0.0.1:8080";
export const operatorCookie = "cloudops_operator";
export const privateHeaders = { "cache-control": "private, no-store", "x-content-type-options": "nosniff" };
export const fail = (status: number, detail: string) => Response.json({ detail }, { status, headers: privateHeaders });

// Cookie authentication must not turn a cross-origin form, navigation or image
// request into an authenticated call. Only this site's JS sets the custom header.
export function fromConsole(req: NextRequest) {
  const site = req.headers.get("sec-fetch-site");
  return req.headers.get("x-operator-console") === "1" && (!site || site === "same-origin");
}

export function cookieOptions(req: NextRequest) {
  const loopback = /^(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?$/i.test(req.headers.get("host") || req.nextUrl.host);
  return {
    httpOnly: true, sameSite: "strict" as const, path: "/api/operator",
    secure: !loopback || req.nextUrl.protocol === "https:" || req.headers.get("x-forwarded-proto") === "https",
  };
}
