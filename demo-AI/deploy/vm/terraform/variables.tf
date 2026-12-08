variable "project_id" {
  type        = string
  description = "GCP project ID"
}

variable "region" {
  type    = string
  default = "us-central1"
}

variable "zone" {
  type    = string
  default = "us-central1-a"
}

variable "name_prefix" {
  type    = string
  default = "cloudops"
}

variable "machine_type" {
  type    = string
  default = "e2-standard-2"
}

variable "boot_disk_gb" {
  type    = number
  default = 40
}

variable "data_disk_gb" {
  type    = number
  default = 50
}

variable "git_repo_url" {
  type        = string
  description = "HTTPS or SSH git URL for this monorepo"
  default     = ""
}

variable "git_branch" {
  type    = string
  default = "main"
}

variable "runtime_env_secret_name" {
  type        = string
  description = "Existing Secret Manager secret containing the complete production /etc/cloudops/env file"

  validation {
    condition     = can(regex("^[A-Za-z0-9_-]+$", var.runtime_env_secret_name))
    error_message = "runtime_env_secret_name must be a Secret Manager secret ID."
  }
}

variable "domain" {
  type        = string
  description = "Optional public DNS for Caddy TLS (e.g. agent.example.com)"
  default     = ""
}

variable "enable_caddy" {
  type    = bool
  default = false
}

variable "enable_public_https" {
  type    = bool
  default = false
}

variable "allowed_cidr_blocks" {
  type        = list(string)
  description = "Restricted CIDRs allowed to hit HTTPS when public HTTPS is enabled"
  default     = []
}

variable "private_api_cidrs" {
  type        = list(string)
  description = "If set, open TCP 8080 to these CIDRs (VPN/office). Prefer empty + IAP tunnel."
  default     = []
}
