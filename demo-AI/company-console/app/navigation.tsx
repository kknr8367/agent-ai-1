"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect } from "react";
import { listenForSessionChanges } from "@/lib/api";

const groups = [
  ["Operator tools", [["/workbench", "Evidence workbench", "W"]]],
  ["Agent operations", [["/", "Mission Control", "01"], ["/approvals", "Approvals", "02"], ["/recovery", "Blockers & fixes", "03"], ["/autopilot", "Autopilot & recovery", "04"], ["/operations", "Quality & operations", "05"]]],
  ["Product & team", [["/products", "Product registry", "06"], ["/org", "Company roles", "07"]]],
  ["Customers", [["/clients", "Client onboarding", "08"], ["/growth", "Sales & LinkedIn", "09"]]],
  ["Platform", [["/agents", "AI agents", "10"], ["/oss", "Open source", "11"], ["/access", "SSH & access", "12"], ["/architecture", "System architecture", "13"]]],
] as const;

export default function Navigation() {
  const active = usePathname();
  useEffect(() => listenForSessionChanges(() => window.location.reload()), []);
  return <aside className="company-sidebar">
    <Link href="/" className="company-brand"><span aria-hidden="true">C</span><strong>CloudOps<small>AI COMPANY</small></strong></Link>
    <nav className="company-nav" aria-label="Company workspace">
      {groups.map(([group, entries]) => <div key={group}>
        <p>{group}</p>
        {entries.map(([url, name, number]) => <Link key={url} href={url} aria-current={active === url ? "page" : undefined}>
          <span aria-hidden="true">{number}</span>{name}
        </Link>)}
      </div>)}
    </nav>
    <p className="company-sidebar-note">Claude Code · Windows bridge</p>
  </aside>;
}
