"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const groups = [
  ["Agent operations", [["/", "Mission Control", "01"], ["/recovery", "Blockers & fixes", "02"], ["/autopilot", "Autopilot & recovery", "03"], ["/operations", "Quality & operations", "04"]]],
  ["Product & team", [["/products", "Product registry", "05"], ["/org", "Company roles", "06"]]],
  ["Customers", [["/clients", "Client onboarding", "07"], ["/growth", "Sales & LinkedIn", "08"]]],
  ["Platform", [["/agents", "AI agents", "09"], ["/oss", "Open source", "10"], ["/access", "SSH & access", "11"]]],
] as const;

export default function Navigation() {
  const active = usePathname();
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
