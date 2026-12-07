# Acceptance tests outline

## Product
- [ ] `POST /accounts` creates account and returns id
- [ ] Create triggers webhook / enqueue to scan-orchestrator
- [ ] `GET /results/latest?account_id=` returns stub domains: security, finops, k8s
- [ ] Dashboards `/security`, `/finops`, `/k8s` render last-scan widgets
- [ ] Adapters expose `run_scan(account) -> NormalizedResult` with TODOs replaced gradually

## Agent
- [ ] `/health` returns ok
- [ ] Mission seed creates backlog tasks
- [ ] Checkpoint file written under `data/checkpoints/task-*.json`
- [ ] Restart resumes unfinished tasks
- [ ] Forbidden shell patterns blocked
- [ ] Bridge offline pauses `claude_code_local` work; reconnect resumes
- [ ] Prod/secrets/IAM create pending approvals
