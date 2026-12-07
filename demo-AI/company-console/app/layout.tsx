import type { Metadata } from "next";
import Navigation from "./navigation";
import "./globals.css";

export const metadata: Metadata = {
  title: "CloudOps AI Company",
  description: "Autonomous product company — CEO to DevOps via Claude Code",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <a href="#company-workspace" className="company-skip">Skip to content</a>
        <div className="company-shell">
          <Navigation />
          <div className="company-content" id="company-workspace">
            <header className="company-header"><span>CloudOps <span className="muted">/ Company workspace</span></span><span className="pill">Operator console</span></header>
            {children}
          </div>
        </div>
      </body>
    </html>
  );
}
