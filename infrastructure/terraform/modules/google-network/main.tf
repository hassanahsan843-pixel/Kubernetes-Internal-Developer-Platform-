# A private network. Machines have no public address and reach the internet through one fixed one.
terraform {
  required_version = "~> 1.17.0"
  required_providers {
    google = { source = "hashicorp/google", version = "8.12.0" }
  }
}

variable "name" { type = string }
variable "region" { type = string }

resource "google_compute_network" "this" {
  name                    = var.name
  auto_create_subnetworks = false
}

resource "google_compute_subnetwork" "this" {
  name                     = var.name
  region                   = var.region
  network                  = google_compute_network.this.id
  ip_cidr_range            = "10.10.0.0/20"
  private_ip_google_access = true
  secondary_ip_range {
    range_name    = "pods"
    ip_cidr_range = "10.20.0.0/16"
  }
  secondary_ip_range {
    range_name    = "services"
    ip_cidr_range = "10.30.0.0/20"
  }
  log_config {
    aggregation_interval = "INTERVAL_10_MIN"
    flow_sampling        = 0.1
    metadata             = "INCLUDE_ALL_METADATA"
  }
}

resource "google_compute_router" "this" {
  name    = var.name
  region  = var.region
  network = google_compute_network.this.id
}

resource "google_compute_address" "out" {
  name   = "${var.name}-out"
  region = var.region
}

resource "google_compute_router_nat" "this" {
  name                               = var.name
  router                             = google_compute_router.this.name
  region                             = var.region
  nat_ip_allocate_option             = "MANUAL_ONLY"
  nat_ips                            = [google_compute_address.out.self_link]
  source_subnetwork_ip_ranges_to_nat = "ALL_SUBNETWORKS_ALL_IP_RANGES"
  log_config {
    enable = true
    filter = "ERRORS_ONLY"
  }
}

# Google runs the database in a network of its own, which is joined to this one.
resource "google_compute_global_address" "managed" {
  name          = "${var.name}-managed"
  purpose       = "VPC_PEERING"
  address_type  = "INTERNAL"
  prefix_length = 20
  network       = google_compute_network.this.id
}

resource "google_service_networking_connection" "managed" {
  network                 = google_compute_network.this.id
  service                 = "servicenetworking.googleapis.com"
  reserved_peering_ranges = [google_compute_global_address.managed.name]
  deletion_policy         = "ABANDON" # it goes with the network. Google refuses to remove it before
}

# Where visitors arrive. The gateway in the cluster takes this address.
resource "google_compute_address" "in" {
  name   = "${var.name}-in"
  region = var.region
}

output "network" { value = google_compute_network.this.id }
output "subnetwork" { value = google_compute_subnetwork.this.id }
output "visitors" { value = google_compute_address.in.address }
# The database waits for this.
output "managed" { value = google_service_networking_connection.managed.id }
