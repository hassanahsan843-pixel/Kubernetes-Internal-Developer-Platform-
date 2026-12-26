mock_provider "google" {}

variables {
  name   = "idp"
  region = "europe-west3"
}

run "machines_reach_google_without_a_public_address" {
  command = plan
  assert {
    condition     = google_compute_subnetwork.this.private_ip_google_access && !google_compute_network.this.auto_create_subnetworks
    error_message = "The network is open or cannot reach Google."
  }
  assert {
    condition     = google_compute_router_nat.this.nat_ip_allocate_option == "MANUAL_ONLY"
    error_message = "The outgoing address must stay the same, because others may allow only it."
  }
}
