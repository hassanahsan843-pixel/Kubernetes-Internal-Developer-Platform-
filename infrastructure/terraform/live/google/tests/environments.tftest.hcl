mock_provider "google" {
  mock_data "google_storage_project_service_account" { defaults = { member = "serviceAccount:storage@example.com" } }
}
mock_provider "random" {}

variables {
  project     = "p"
  domain      = "example.com"
  environment = "production"
  zones       = ["europe-west3-a", "europe-west3-b", "europe-west3-c"]
  pools = {
    system   = { machine = "e2-standard-4", min = 1, max = 2 }
    services = { machine = "e2-standard-4", min = 1, max = 4 }
  }
  database    = { tier = "db-custom-2-7680", standby = true }
  backup_days = 35
  protected   = true
}

run "every_name_leads_to_the_gateway" {
  command = plan
  assert {
    condition     = toset(keys(google_dns_record_set.this)) == toset(["idp", "login", "*.dev", "*.staging", "*.production"])
    error_message = "A name is missing."
  }
  assert {
    condition     = output.installation.issuer == "https://login.example.com/realms/idp" && output.installation.location == "europe-west3"
    error_message = "The installation is described wrongly."
  }
}

run "one_zone_is_enough_for_trying" {
  command = plan
  variables {
    environment = "development"
    zones       = ["europe-west3-a"]
  }
  assert {
    condition     = output.installation.location == "europe-west3-a"
    error_message = "One zone must cost only one control plane."
  }
}

run "two_zones_are_refused" {
  command = plan
  variables { zones = ["europe-west3-a", "europe-west3-b"] }
  expect_failures = [var.zones]
}
