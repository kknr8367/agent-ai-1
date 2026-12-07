terraform {
  required_version = ">= 1.5.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.40"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
  zone    = var.zone
}

resource "google_compute_address" "agent" {
  name   = "${var.name_prefix}-agent-ip"
  region = var.region
}

resource "google_compute_disk" "data" {
  name = "${var.name_prefix}-agent-data"
  type = "pd-ssd"
  zone = var.zone
  size = var.data_disk_gb
}

resource "google_compute_instance" "agent" {
  name         = "${var.name_prefix}-agent"
  machine_type = var.machine_type
  zone         = var.zone
  tags         = ["cloudops-agent"]

  boot_disk {
    initialize_params {
      image = "ubuntu-os-cloud/ubuntu-2404-lts-amd64"
      size  = var.boot_disk_gb
      type  = "pd-balanced"
    }
  }

  attached_disk {
    source      = google_compute_disk.data.id
    device_name = "cloudops-data"
    mode        = "READ_WRITE"
  }

  network_interface {
    network = "default"
    access_config {
      nat_ip = google_compute_address.agent.address
    }
  }

  metadata = {
    enable-oslogin = "TRUE"
    user-data = templatefile("${path.module}/../cloud-init.yaml", {
      git_repo_url   = var.git_repo_url
      git_branch     = var.git_branch
      bridge_token   = var.bridge_token
      api_token      = var.api_token
      domain         = var.domain
      enable_caddy   = var.enable_caddy
      anthropic_key  = var.anthropic_api_key
      executor_mode  = var.executor_mode
    })
  }

  service_account {
    email  = google_service_account.agent.email
    scopes = ["cloud-platform"]
  }

  scheduling {
    automatic_restart   = true
    on_host_maintenance = "MIGRATE"
    preemptible         = false
  }

  labels = {
    app     = "cloudops-agent"
    purpose = "autodev-orchestrator"
  }
}

resource "google_service_account" "agent" {
  account_id   = "${var.name_prefix}-agent"
  display_name = "CloudOps Autodev Agent VM"
}

# Prefer IAP SSH; open 443 only when using a domain + Caddy.
resource "google_compute_firewall" "iap_ssh" {
  name    = "${var.name_prefix}-allow-iap-ssh"
  network = "default"

  allow {
    protocol = "tcp"
    ports    = ["22"]
  }

  source_ranges = ["35.235.240.0/20"] # IAP
  target_tags   = ["cloudops-agent"]
}

resource "google_compute_firewall" "agent_https" {
  count   = var.enable_public_https ? 1 : 0
  name    = "${var.name_prefix}-allow-https"
  network = "default"

  allow {
    protocol = "tcp"
    ports    = ["443"]
  }

  source_ranges = var.allowed_cidr_blocks
  target_tags   = ["cloudops-agent"]
}

# Direct 8080 only for private/VPN CIDRs (disabled by default).
resource "google_compute_firewall" "agent_api_private" {
  count   = length(var.private_api_cidrs) > 0 ? 1 : 0
  name    = "${var.name_prefix}-allow-api-private"
  network = "default"

  allow {
    protocol = "tcp"
    ports    = ["8080"]
  }

  source_ranges = var.private_api_cidrs
  target_tags   = ["cloudops-agent"]
}
