mock_provider "kind" {}

variables {
  name       = "test"
  node_image = "kindest/node:v1@sha256:0000000000000000000000000000000000000000000000000000000000000000"
  ports      = { api = 26443, http = 28080, https = 28443 }
  memory_mb  = { control_plane = 2560, worker = 2560 }
}

run "only_this_computer_can_reach_it" {
  command = plan
  assert {
    condition = alltrue(flatten([for c in kind_cluster.this.kind_config : [
      for n in c.node : [for p in n.extra_port_mappings : p.listen_address == "127.0.0.1"]
    ]])) && kind_cluster.this.kind_config[0].networking[0].api_server_address == "127.0.0.1"
    error_message = "A port is open to the network."
  }
  assert {
    condition     = length(terraform_data.node) == 3
    error_message = "Every node needs a memory limit."
  }
}

run "image_without_digest_is_refused" {
  command = plan
  variables { node_image = "kindest/node:v1" }
  expect_failures = [var.node_image]
}

run "shared_port_is_refused" {
  command = plan
  variables { ports = { api = 28080, http = 28080, https = 28443 } }
  expect_failures = [var.ports]
}

run "too_little_memory_is_refused" {
  command = plan
  variables { memory_mb = { control_plane = 512, worker = 2048 } }
  expect_failures = [var.memory_mb]
}
