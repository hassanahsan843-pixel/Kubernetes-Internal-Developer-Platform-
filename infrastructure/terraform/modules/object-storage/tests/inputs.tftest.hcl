mock_provider "kubernetes" {}
mock_provider "random" {}

variables {
  name        = "orders-data"
  service     = "orders"
  environment = "dev"
}

run "only_its_own_service_can_connect" {
  command = plan
  assert {
    condition = (kubernetes_network_policy_v1.access.spec[0].ingress[0].from[0].namespace_selector[0].match_labels
    == tomap({ "kubernetes.io/metadata.name" = "orders-dev" }))
    error_message = "Another namespace can connect."
  }
  assert {
    condition     = output.connection.port == 8333 && output.connection.secret == { namespace = "data-dev", name = "orders-data-app" }
    error_message = "The connection details are wrong."
  }
}

run "bad_name_is_refused" {
  command = plan
  variables { name = "Orders_DB" }
  expect_failures = [var.name]
}

run "unknown_size_is_refused" {
  command = plan
  variables { size = "huge" }
  expect_failures = [var.size]
}

run "unknown_environment_is_refused" {
  command = plan
  variables { environment = "test" }
  expect_failures = [var.environment]
}

run "too_much_storage_is_refused" {
  command = plan
  variables { storage_gb = 21 }
  expect_failures = [var.storage_gb]
}
