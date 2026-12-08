"""Runtime configuration for the agent control plane."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "CloudOps Autodev Agent"
    host: str = "0.0.0.0"
    port: int = 8080
    database_url: str = Field(default="sqlite:///./data/agent.db", repr=False)
    database_pool_mode: Literal["direct", "session", "transaction"] = "direct"
    redis_url: str | None = None

    # Auth for bridge + API
    bridge_token: str = Field(default="dev-bridge-token-change-me", repr=False)
    api_token: str = Field(default="dev-api-token-change-me", repr=False)
    agent_production_mode: bool = False
    agent_operator_keys: str = Field(default="", repr=False)
    agent_console_url: str = "http://127.0.0.1:3100/"

    # Workspace the agent builds against (on VM); laptop bridge uses its own clone
    workspace_path: str = "../product"

    mission_pack: str = "cloudops-platform"
    legacy_mission_enabled: bool = True

    # Brain = Claude Code on laptop ONLY (subscription). No Anthropic API.
    executor_mode: Literal["claude_code_local"] = "claude_code_local"
    # Hard kill-switch: never call Anthropic HTTP API from the VM
    disable_anthropic_api: bool = True

    # Ignored leftovers from older env files (API path removed)
    anthropic_api_key: str | None = Field(default=None, repr=False)
    anthropic_model: str = "unused-claude-code-only"

    # Optional OpenRouter reasoning layer. It handles planning/report roles;
    # code-writing and repository verification stay on the sandboxed bridge.
    openrouter_enabled: bool = False
    openrouter_api_key: str = Field(default="", repr=False)
    openrouter_secret_name: str = "openrouter-api-key"
    openrouter_model: str = "openrouter/auto"
    openrouter_fallback_models: str = ""
    openrouter_timeout_seconds: int = Field(default=90, ge=10, le=300)
    openrouter_max_tokens: int = Field(default=3000, ge=64, le=16000)
    # Optional LangGraph planner for the audit workflow's gap_planner role. Runs
    # server-side through OpenRouter; code edits stay on the sandboxed bridge.
    langgraph_enabled: bool = False

    @field_validator("executor_mode", mode="before")
    @classmethod
    def _force_claude_code(cls, v: Any) -> str:
        # Coerce legacy auto/anthropic_api → claude_code_local
        if v in (None, "", "auto", "anthropic_api", "claude_api"):
            return "claude_code_local"
        return "claude_code_local"

    # Which "brain" runs coding packets by default. byo_provider's loop runs ON
    # THE BRIDGE (not the VM), so it does not reintroduce Anthropic HTTP here.
    # A product may override per-mission via Product.meta["brain"].
    default_brain: Literal["claude_code_subscription", "byo_provider"] = "claude_code_subscription"

    @field_validator("default_brain", mode="before")
    @classmethod
    def _valid_brain(cls, v: Any) -> str:
        return v if v in ("claude_code_subscription", "byo_provider") else "claude_code_subscription"

    # Bridge / laptop availability
    bridge_heartbeat_ttl_seconds: int = 90
    pause_when_bridge_offline: bool = True

    # Git sync: laptop Claude Code edits a clone, pushes; VM pulls after each packet
    git_remote_url: str | None = None
    git_branch: str = "autodev/cloudops"
    git_auto_commit: bool = True
    git_auto_push: bool = True
    git_author_name: str = "CloudOps Autodev"
    git_author_email: str = "autodev@localhost"

    # Scheduler — turbo when power_mode
    mission_tick_seconds: int = 8
    enable_scheduler: bool = True

    # Spend / safety
    policies_path: str = "policies/safety.yaml"
    daily_spend_cap_usd: float = 250.0

    # Unattended autopilot (Windows Server + GCP VM).
    # Secure by default: autonomy is OPT-IN. Running unattended with blanket
    # auto-approval on a production system (especially secrets/IAM/prod deploys)
    # must be a deliberate choice set in .env, never the shipped default.
    unattended_mode: bool = False
    auto_approve: bool = False
    # Safe middle ground: when true, the agent auto-clears only GENUINELY low-risk
    # approval gates (general kind) so the console only ever asks you about
    # high-stakes decisions (secrets, IAM, prod deploy, spend overrides). Those
    # always wait for a human regardless of this flag. Does not require unattended.
    auto_approve_low_risk: bool = False

    auto_deploy_staging: bool = False
    auto_deploy_production: bool = False
    gcp_project_id: str | None = None
    gcp_region: str = "us-central1"
    cloudrun_deploy_script: str = "../deploy/cloudrun/deploy.sh"

    # Living system
    living_system_enabled: bool = True
    living_tick_seconds: int = 20
    living_max_slice_attempts: int = 5
    watchdog_enabled: bool = True
    watchdog_product_services: bool = True
    watchdog_tick_seconds: int = 30
    bridge_packet_lease_minutes: int = 45
    bridge_packet_recoveries: int = Field(default=2, ge=0, le=10)

    # AI Company
    company_enabled: bool = True
    company_tick_seconds: int = 8
    upgrade_research_days: int = Field(default=7, ge=0, le=90)

    # Quality & Operations (single VM). The API never accepts arbitrary test URLs.
    ops_staging_health_url: str = ""
    ops_release_runner_token: str = Field(default="", repr=False)
    ops_allow_prod_releases: bool = False
    ops_disk_watermark: float = Field(default=0.85, ge=0.5, le=0.99)
    # Comma-separated security gates (secret_scan, sast, dependency_audit,
    # dast_baseline) that automated QA must report as passing on the pinned revision.
    quality_required_checks: str = ""

    @field_validator("quality_required_checks")
    @classmethod
    def _known_checks(cls, v: str) -> str:
        names = {name.strip() for name in v.split(",") if name.strip()}
        unknown = names - {"secret_scan", "sast", "dependency_audit", "dast_baseline"}
        if unknown:
            raise ValueError(f"Unknown QUALITY_REQUIRED_CHECKS: {', '.join(sorted(unknown))}")
        return ",".join(sorted(names))

    @property
    def required_checks(self) -> frozenset[str]:
        return frozenset(name for name in self.quality_required_checks.split(",") if name)

    # Secret values may use the local demo store only outside production.
    # Production uses workload identity + GCP Secret Manager.
    secret_backend: Literal["local", "gcp"] = "local"
    # Separate from login/provider credentials; provision via the host's secret manager.
    # Missing key disables workbench credential creation/use, not the existing control plane.
    workbench_vault_key: str = Field(default="", repr=False)
    workbench_provider_routes: str = Field(default="", repr=False)
    # Optional administrator-bound PostgreSQL identity for fixed SELECT 1 checks.
    # Host/port/user/database come only from this password-free configuration.
    workbench_postgres_target: str = Field(default="", repr=False)
    workbench_postgres_ca_file: str = ""

    # Production data plane. Supabase Postgres remains the operational source
    # of truth; BigQuery receives an asynchronous audit copy and GCS receives
    # encrypted-at-rest logical archives. No service-account key files are used.
    bigquery_enabled: bool = False
    bigquery_project_id: str | None = None
    bigquery_dataset: str = "horizonvigil_agent"
    bigquery_audit_table: str = "operator_audit"
    bigquery_location: str = "US"
    bigquery_flush_seconds: int = Field(default=30, ge=10, le=3600)
    gcs_archive_bucket: str | None = None
    gcs_archive_prefix: str = "agent-control-plane"
    gcs_archive_hours: int = Field(default=24, ge=1, le=168)

    # POWER MODE — maximum throughput / productivity
    power_mode: bool = True
    power_parallel_goals: int = 3
    power_collapse_roles: bool = True
    power_burst_enabled: bool = True
    power_burst_seconds: int = 10
    power_parallel_burst: bool = True
    power_bridge_workers: int = 2

    # Paths
    data_dir: str = "./data"
    logs_dir: str = "./data/logs"

    @property
    def workspace(self) -> Path:
        return Path(self.workspace_path).resolve()

    @property
    def data_path(self) -> Path:
        return Path(self.data_dir).resolve()

    @property
    def repo_root(self) -> Path:
        # product/ sibling monorepo root when workspace is .../product
        ws = self.workspace
        return ws.parent if ws.name == "product" else ws


@lru_cache
def get_settings() -> Settings:
    return Settings()
