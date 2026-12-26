mock_provider "google" {
  mock_ephemeral "google_secret_manager_secret_version" { defaults = { secret_data = "x" } }
}
mock_provider "random" {}

variables {
  name      = "idp"
  region    = "europe-west3"
  network   = "projects/p/global/networks/n"
  key       = "projects/p/locations/l/keyRings/r/cryptoKeys/data"
  tier      = "db-custom-1-3840"
  standby   = true
  protected = true
  databases = ["idp"]
  logins    = ["idp_app"]
}

run "it_is_private_and_can_go_back_to_any_minute" {
  command = plan
  assert {
    condition = (!google_sql_database_instance.this.settings[0].ip_configuration[0].ipv4_enabled
    && google_sql_database_instance.this.settings[0].ip_configuration[0].ssl_mode == "ENCRYPTED_ONLY")
    error_message = "The database is reachable from outside or without encryption."
  }
  assert {
    condition     = google_sql_database_instance.this.settings[0].backup_configuration[0].point_in_time_recovery_enabled
    error_message = "It cannot go back to a minute."
  }
  assert {
    condition     = google_sql_database_instance.this.settings[0].availability_type == "REGIONAL"
    error_message = "There is no standby."
  }
  assert {
    condition     = one([for f in google_sql_database_instance.this.settings[0].database_flags : f.value if f.name == "max_connections"]) == "150"
    error_message = "The platform's chart counts on 150 connections."
  }
}
