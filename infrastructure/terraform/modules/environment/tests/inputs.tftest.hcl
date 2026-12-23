mock_provider "kubernetes" {}

variables {
  name        = "data-dev"
  environment = "dev"
  quota       = { cpu = "1", memory = "2Gi", storage = "10Gi", pods = 10 }
}

run "closed_and_restricted" {
  command = plan
  assert {
    condition     = kubernetes_namespace_v1.this.metadata[0].labels["pod-security.kubernetes.io/enforce"] == "restricted"
    error_message = "Pods are not restricted."
  }
  assert {
    condition = (length(kubernetes_network_policy_v1.closed.spec[0].ingress) == 0
    && toset(kubernetes_network_policy_v1.closed.spec[0].policy_types) == toset(["Ingress", "Egress"]))
    error_message = "Traffic can come in."
  }
}

run "unknown_environment_is_refused" {
  command = plan
  variables { environment = "test" }
  expect_failures = [var.environment]
}

run "bad_name_is_refused" {
  command = plan
  variables { name = "Data Dev" }
  expect_failures = [var.name]
}
