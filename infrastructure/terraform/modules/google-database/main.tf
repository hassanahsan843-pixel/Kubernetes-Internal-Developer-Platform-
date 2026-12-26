# PostgreSQL for the platform and Keycloak. Google saves it daily and keeps every change of the last
# week, so it can go back to any minute.
terraform {
  required_version = "~> 1.17.0"
  required_providers {
    google = { source = "hashicorp/google", version = "8.12.0" }
    random = { source = "hashicorp/random", version = "3.9.1" }
  }
}

variable "name" { type = string }
variable "region" { type = string }
variable "network" { type = string }
variable "key" { type = string }
variable "tier" { type = string }
variable "standby" {
  description = "A second machine in another zone that takes over by itself. It doubles the price."
  type        = bool
}
variable "protected" { type = bool }
variable "databases" { type = set(string) }
variable "logins" {
  description = "Who may do what is set by infrastructure/google/platform/roles.sql."
  type        = set(string)
}
variable "password_version" {
  description = "Raise it to replace all passwords."
  type        = number
  default     = 1
}

# Google blocks the name of a deleted instance for a week.
resource "random_id" "this" { byte_length = 3 }

resource "google_sql_database_instance" "this" {
  name                = "${var.name}-${random_id.this.hex}"
  region              = var.region
  database_version    = "POSTGRES_18"
  encryption_key_name = var.key
  deletion_protection = var.protected
  settings {
    tier                        = var.tier
    edition                     = "ENTERPRISE"
    availability_type           = var.standby ? "REGIONAL" : "ZONAL"
    disk_type                   = "PD_SSD"
    disk_size                   = 10
    disk_autoresize_limit       = 100
    deletion_protection_enabled = var.protected
    ip_configuration {
      ipv4_enabled    = false
      private_network = var.network
      ssl_mode        = "ENCRYPTED_ONLY"
    }
    backup_configuration {
      enabled                        = true
      point_in_time_recovery_enabled = true
      transaction_log_retention_days = 7
      start_time                     = "02:00"
      backup_retention_settings { retained_backups = 14 }
    }
    maintenance_window {
      day          = 7
      hour         = 3
      update_track = "stable"
    }
    # The chart of the platform counts on this number: database.maxConnections.
    database_flags {
      name  = "max_connections"
      value = "150"
    }
    database_flags {
      name  = "log_lock_waits"
      value = "on"
    }
    insights_config { query_insights_enabled = true }
  }
}

resource "google_sql_database" "this" {
  for_each = var.databases
  name     = each.key
  instance = google_sql_database_instance.this.name
}

# Passwords are made while Terraform runs, go to the database and the secret store, and are
# forgotten. They are in no plan and in no state.
ephemeral "random_password" "this" {
  for_each = var.logins
  length   = 40
  special  = false
}

resource "google_secret_manager_secret" "this" {
  for_each  = var.logins
  secret_id = "database-${each.key}"
  replication {
    user_managed {
      replicas { location = var.region }
    }
  }
}

resource "google_secret_manager_secret_version" "this" {
  for_each               = var.logins
  secret                 = google_secret_manager_secret.this[each.key].id
  secret_data_wo         = ephemeral.random_password.this[each.key].result
  secret_data_wo_version = var.password_version
}

# Read back, so that the database always gets the one that was kept.
ephemeral "google_secret_manager_secret_version" "kept" {
  for_each = var.logins
  secret   = google_secret_manager_secret_version.this[each.key].secret
}

resource "google_sql_user" "this" {
  for_each            = var.logins
  name                = each.key
  instance            = google_sql_database_instance.this.name
  password_wo         = ephemeral.google_secret_manager_secret_version.kept[each.key].secret_data
  password_wo_version = var.password_version
}

# The same name everywhere, so no address has to be written into Git. Only this network knows it.
resource "google_dns_managed_zone" "inside" {
  name       = "${var.name}-inside"
  dns_name   = "idp.internal."
  visibility = "private"
  private_visibility_config {
    networks { network_url = var.network }
  }
}

resource "google_dns_record_set" "database" {
  managed_zone = google_dns_managed_zone.inside.name
  name         = "database.idp.internal."
  type         = "A"
  ttl          = 60
  rrdatas      = [google_sql_database_instance.this.private_ip_address]
}

output "address" { value = trimsuffix(google_dns_record_set.database.name, ".") }
output "secrets" {
  description = "Where each password is kept."
  value       = { for name, secret in google_secret_manager_secret.this : name => secret.secret_id }
}
