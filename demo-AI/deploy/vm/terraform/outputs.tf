output "external_ip" {
  value       = google_compute_address.agent.address
  description = "Public IP of the agent VM"
}

output "instance_name" {
  value = google_compute_instance.agent.name
}

output "ssh_iap_command" {
  value = "gcloud compute ssh ${google_compute_instance.agent.name} --zone ${var.zone} --tunnel-through-iap"
}

output "bridge_url_http" {
  value       = "http://${google_compute_address.agent.address}:8080"
  description = "Use only over VPN/private CIDR or SSH tunnel — prefer IAP"
}

output "bridge_url_https" {
  value       = var.domain != "" ? "https://${var.domain}" : ""
  description = "Public HTTPS URL when Caddy + domain configured"
}

output "laptop_bridge_command" {
  value = <<-EOT
    # Preferred (IAP tunnel — no public 8080):
    gcloud compute start-iap-tunnel ${google_compute_instance.agent.name} 8080 --local-host-port=localhost:8080 --zone ${var.zone}
    make bridge AGENT_URL=http://127.0.0.1:8080

    # Or direct (only if private_api_cidrs / VPN opened):
    make bridge AGENT_URL=http://${google_compute_address.agent.address}:8080
  EOT
}
