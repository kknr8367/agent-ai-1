# PRD — Centralized Multi-Cloud Management Platform

## Outcome
Enterprise-grade platform: **connect AWS, Azure, GCP once**; Prowler, FinOps, Kubernetes, Inventory, Compliance, and future apps reuse the Account Hub. Independent dashboards + unified overview.

## Requirements map

### 1. Centralized Cloud Account Management
- Multi-account AWS / Azure / GCP (+ optional kubeconfig)
- Secure auth: IAM roles, service principals, WIF (short-lived preferred)
- Auto-discovery of resources
- Central account/resource dashboard

### 2. Integrated tools
- **Prowler** — security, compliance, misconfig, vulns
- **FinOps** — cost, budget, forecast, savings
- **Kubernetes** — EKS/AKS/GKE inventory, security, utilization, OpenCost
- Future tools via adapter registry

### 3. Independent dashboards
- Prowler Security
- FinOps Cost
- Kubernetes
- Cloud Resource Inventory
- Compliance & Vulnerability
- Each pulls accounts via the hub (no separate creds)

### 4. Unified overview
- Accounts, resources, security, spend, K8s health, alerts, overall health

### 5. Architecture
`Clouds → Account Hub → Scanners → App Dashboards → Overview`  
RBAC, audit, tenant isolation, API between services, independent scale.

### 6. Scalability
- Onboard accounts anytime
- Add apps without redesign
- Scheduled + on-demand scans
- Central alerting hooks
- Independent deploy per service

## AI Company ownership
The AI agent (CEO→…→DevOps + Client Success + Sales + Research + Agent Adopter) builds/heals/upgrades this product from scratch, mid-flight, or production using Claude Code on Windows against the GCP VM.

## Non-goals (still policy-blocked)
- `terraform destroy`, force-push, project delete
- Storing plaintext cloud keys in git
