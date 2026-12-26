mock_provider "google" {}

variables {
  name        = "idp"
  project     = "p"
  location    = "europe-west3"
  zones       = ["europe-west3-a", "europe-west3-b", "europe-west3-c"]
  network     = "n"
  subnetwork  = "s"
  secrets_key = "projects/p/locations/l/keyRings/r/cryptoKeys/cluster"
  protected   = true
  pools = {
    system   = { machine = "e2-standard-4", min = 1, max = 2 }
    services = { machine = "e2-standard-4", min = 1, max = 4 }
  }
}

run "it_is_closed" {
  command = plan
  assert {
    condition = (google_container_cluster.this.private_cluster_config[0].enable_private_nodes
    && !google_container_cluster.this.control_plane_endpoints_config[0].ip_endpoints_config[0].enabled)
    error_message = "The cluster has a public address."
  }
  assert {
    condition     = google_container_cluster.this.database_encryption[0].state == "ENCRYPTED"
    error_message = "Secrets are not locked with our own key."
  }
  assert {
    condition     = google_container_cluster.this.datapath_provider == "ADVANCED_DATAPATH"
    error_message = "Nothing would enforce the network policies."
  }
  assert {
    condition     = google_container_cluster.this.deletion_protection
    error_message = "Production could be deleted."
  }
}

run "pods_cannot_borrow_the_machines_account" {
  command = plan
  assert {
    condition     = alltrue([for p in google_container_node_pool.this : p.node_config[0].workload_metadata_config[0].mode == "GKE_METADATA"])
    error_message = "Pods can act as the machine."
  }
  assert {
    condition     = google_project_iam_member.nodes.role == "roles/container.defaultNodeServiceAccount"
    error_message = "The machines may do more than they need."
  }
}

run "both_groups_of_machines_are_needed" {
  command = plan
  variables { pools = { system = { machine = "e2-standard-4", min = 1, max = 2 } } }
  expect_failures = [var.pools]
}
