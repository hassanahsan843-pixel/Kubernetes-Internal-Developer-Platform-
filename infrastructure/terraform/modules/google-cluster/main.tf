# A cluster with private machines: one group for the platform itself, one for the services.
terraform {
  required_version = "~> 1.17.0"
  required_providers {
    google = { source = "hashicorp/google", version = "8.12.0" }
  }
}

variable "name" { type = string }
variable "project" { type = string }
variable "location" {
  description = "A region for three copies of the control plane, or a zone for one."
  type        = string
}
variable "zones" { type = list(string) }
variable "network" { type = string }
variable "subnetwork" { type = string }
variable "secrets_key" {
  description = "Key that locks the cluster's own Secrets."
  type        = string
}
variable "pools" {
  description = "Machines for each zone."
  type = map(object({
    machine = string
    min     = number
    max     = number
    spot    = optional(bool, false)
  }))
  validation {
    condition     = toset(keys(var.pools)) == toset(["system", "services"])
    error_message = "Name exactly the pools system and services."
  }
}
variable "protected" { type = bool }

# The machines' own account. It writes logs and numbers and can do nothing else.
resource "google_service_account" "nodes" {
  account_id   = "${var.name}-nodes"
  display_name = "Machines of ${var.name}"
}

resource "google_project_iam_member" "nodes" {
  project = var.project
  role    = "roles/container.defaultNodeServiceAccount"
  member  = google_service_account.nodes.member
}

resource "google_container_cluster" "this" {
  name                     = var.name
  location                 = var.location
  node_locations           = var.zones == [var.location] ? null : var.zones
  network                  = var.network
  subnetwork               = var.subnetwork
  networking_mode          = "VPC_NATIVE"
  datapath_provider        = "ADVANCED_DATAPATH" # enforces the network policies
  remove_default_node_pool = true
  initial_node_count       = 1
  deletion_protection      = var.protected

  ip_allocation_policy {
    cluster_secondary_range_name  = "pods"
    services_secondary_range_name = "services"
  }
  private_cluster_config { enable_private_nodes = true }
  # No address at all, neither public nor private. The way in is a name at Google that asks who is
  # there before anything reaches the cluster, so no list of trusted networks is needed.
  control_plane_endpoints_config {
    dns_endpoint_config { allow_external_traffic = true }
    ip_endpoints_config { enabled = false }
  }
  master_auth {
    client_certificate_config { issue_client_certificate = false }
  }
  release_channel { channel = "STABLE" }
  workload_identity_config { workload_pool = "${var.project}.svc.id.goog" }
  database_encryption {
    state    = "ENCRYPTED"
    key_name = var.secrets_key
  }
  secret_manager_config { enabled = false }
  # The platform brings its own Prometheus and Loki. These are Google's view of the cluster itself.
  logging_config { enable_components = ["SYSTEM_COMPONENTS", "APISERVER"] }
  monitoring_config {
    enable_components = ["SYSTEM_COMPONENTS"]
    managed_prometheus { enabled = false }
  }
  addons_config {
    http_load_balancing { disabled = false }
    gce_persistent_disk_csi_driver_config { enabled = true }
  }
  maintenance_policy {
    recurring_window {
      start_time = "2027-01-02T01:00:00Z"
      end_time   = "2027-01-02T07:00:00Z"
      recurrence = "FREQ=WEEKLY;BYDAY=SA,SU"
    }
  }
  node_config {
    service_account = google_service_account.nodes.email
    shielded_instance_config { enable_secure_boot = true }
    workload_metadata_config { mode = "GKE_METADATA" }
  }
  resource_labels = { platform = var.name }
  lifecycle { ignore_changes = [node_config] }
}

resource "google_container_node_pool" "this" {
  for_each       = var.pools
  name           = each.key
  cluster        = google_container_cluster.this.id
  node_locations = var.zones
  autoscaling {
    min_node_count = each.value.min
    max_node_count = each.value.max
  }
  management {
    auto_repair  = true
    auto_upgrade = true
  }
  upgrade_settings {
    max_surge       = 1
    max_unavailable = 0
  }
  node_config {
    machine_type    = each.value.machine
    spot            = each.value.spot
    disk_type       = "pd-balanced"
    disk_size_gb    = 50
    service_account = google_service_account.nodes.email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    labels          = { "idp/pool" = each.key, platform = var.name }
    metadata        = { disable-legacy-endpoints = "true" }
    shielded_instance_config {
      enable_secure_boot          = true
      enable_integrity_monitoring = true
    }
    workload_metadata_config { mode = "GKE_METADATA" } # pods cannot borrow the machine's account
    # Services go to their own machines unless they are full. Nothing breaks where there are no pools.
    dynamic "taint" {
      for_each = each.key == "system" ? [1] : []
      content {
        key    = "idp/pool"
        value  = "system"
        effect = "PREFER_NO_SCHEDULE"
      }
    }
  }
  lifecycle { ignore_changes = [initial_node_count] }
}

output "name" { value = google_container_cluster.this.name }
output "location" { value = google_container_cluster.this.location }
output "endpoint" {
  value = google_container_cluster.this.control_plane_endpoints_config[0].dns_endpoint_config[0].endpoint
}
output "pool" {
  description = "Google's name for the cluster's own accounts. Known once the cluster exists."
  value       = google_container_cluster.this.workload_identity_config[0].workload_pool
}
