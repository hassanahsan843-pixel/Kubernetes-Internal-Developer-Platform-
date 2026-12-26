# Everything at Google that the platform needs. One Google project and one state for each of
# development, staging and production. What runs inside comes from live/google-platform and Git.
terraform {
  required_version = "~> 1.17.0"
  required_providers {
    google = { source = "hashicorp/google", version = "8.12.0" }
    random = { source = "hashicorp/random", version = "3.9.1" }
  }
  backend "gcs" { prefix = "google" } # -backend-config=bucket=PROJECT-terraform
}

variable "project" { type = string }
variable "domain" {
  description = "The platform gets idp.DOMAIN and login.DOMAIN, services NAME.dev.DOMAIN and so on."
  type        = string
  validation {
    condition     = can(regex("^[a-z0-9-]+(\\.[a-z0-9-]+)+$", var.domain))
    error_message = "Use a domain such as example.com."
  }
}
variable "environment" {
  type = string
  validation {
    condition     = contains(["development", "staging", "production"], var.environment)
    error_message = "Use development, staging or production."
  }
}
variable "region" {
  type    = string
  default = "europe-west3"
}
variable "zones" {
  description = "One zone is cheap. With three, the loss of one interrupts nothing."
  type        = list(string)
  validation {
    condition     = contains([1, 3], length(var.zones))
    error_message = "Use one zone or three."
  }
}
variable "pools" {
  type = map(object({ machine = string, min = number, max = number, spot = optional(bool, false) }))
}
variable "database" { type = object({ tier = string, standby = bool }) }
variable "backup_days" { type = number }
variable "protected" {
  description = "Refuses to delete the cluster and the database."
  type        = bool
}

provider "google" {
  project = var.project
  region  = var.region
}

locals {
  name = "idp" # each environment has a project of its own, so nothing else is called that
  many = length(var.zones) > 1
}

data "google_project" "this" {}
data "google_storage_project_service_account" "this" {}

module "network" {
  source = "../../modules/google-network"
  name   = local.name
  region = var.region
}

module "keys" {
  source = "../../modules/google-keys"
  name   = local.name
  region = var.region
  users = {
    cluster = ["serviceAccount:service-${data.google_project.this.number}@container-engine-robot.iam.gserviceaccount.com"]
    data    = ["serviceAccount:service-${data.google_project.this.number}@gcp-sa-cloud-sql.iam.gserviceaccount.com", data.google_storage_project_service_account.this.member]
  }
}

module "cluster" {
  source      = "../../modules/google-cluster"
  name        = local.name
  project     = var.project
  location    = local.many ? var.region : var.zones[0]
  zones       = var.zones
  network     = module.network.network
  subnetwork  = module.network.subnetwork
  secrets_key = module.keys.keys["cluster"]
  pools       = var.pools
  protected   = var.protected
}

module "database" {
  source     = "../../modules/google-database"
  name       = local.name
  region     = var.region
  network    = module.network.network
  key        = module.keys.keys["data"]
  tier       = var.database.tier
  standby    = var.database.standby
  protected  = var.protected
  databases  = ["idp", "keycloak"]
  logins     = ["postgres", "idp_owner", "idp_app", "keycloak"]
  depends_on = [module.network]
}

module "backups" {
  source   = "../../modules/google-storage"
  name     = "${var.project}-backups"
  location = var.region
  key      = module.keys.keys["data"]
  days     = var.backup_days
  writers  = [local.accounts.backup]
}

# --- Who inside the cluster may do what at Google ---

locals {
  # Without keys: Google knows the cluster's accounts by their namespace and name.
  within = "principal://iam.googleapis.com/projects/${data.google_project.this.number}/locations/global/workloadIdentityPools/${module.cluster.pool}/subject/ns"
  accounts = {
    vault        = "${local.within}/vault/sa/vault"
    backup       = "${local.within}/vault/sa/vault-backup"
    certificates = "${local.within}/cert-manager/sa/cert-manager"
    secrets      = "${local.within}/idp-platform/sa/secrets"
  }
}

resource "google_kms_crypto_key_iam_member" "vault" {
  for_each      = toset(["roles/cloudkms.cryptoKeyEncrypterDecrypter", "roles/cloudkms.viewer"])
  crypto_key_id = module.keys.vault
  role          = each.key
  member        = local.accounts.vault
}

resource "google_dns_managed_zone_iam_member" "certificates" {
  managed_zone = google_dns_managed_zone.this.name
  role         = "roles/dns.admin"
  member       = local.accounts.certificates
}

# To find the zone. It shows names that are public anyway.
resource "google_project_iam_member" "certificates" {
  project = var.project
  role    = "roles/dns.reader"
  member  = local.accounts.certificates
}

resource "google_secret_manager_secret_iam_member" "platform" {
  for_each  = merge(module.database.secrets, { for name, secret in google_secret_manager_secret.platform : name => secret.secret_id })
  secret_id = each.value
  role      = "roles/secretmanager.secretAccessor"
  member    = local.accounts.secrets
}

# --- Keys that only the platform uses, made here and in no state ---

ephemeral "random_password" "platform" {
  for_each = toset(["oidc", "cookie", "login-admin"])
  length   = 32 # the cookie key needs exactly that many characters
  special  = false
}

resource "google_secret_manager_secret" "platform" {
  for_each  = toset(["oidc", "cookie", "login-admin"])
  secret_id = "platform-${each.key}"
  replication {
    user_managed {
      replicas { location = var.region }
    }
  }
}

resource "google_secret_manager_secret_version" "platform" {
  for_each               = google_secret_manager_secret.platform
  secret                 = each.value.id
  secret_data_wo         = ephemeral.random_password.platform[each.key].result
  secret_data_wo_version = 1
}

# --- Names ---

resource "google_dns_managed_zone" "this" {
  name     = local.name
  dns_name = "${var.domain}."
  dnssec_config { state = "on" }
}

resource "google_dns_record_set" "this" {
  for_each     = toset(["idp", "login", "*.dev", "*.staging", "*.production"])
  managed_zone = google_dns_managed_zone.this.name
  name         = "${each.key}.${var.domain}."
  type         = "A"
  ttl          = 300
  rrdatas      = [module.network.visitors]
}

# Only this authority may issue certificates for the domain.
resource "google_dns_record_set" "authority" {
  managed_zone = google_dns_managed_zone.this.name
  name         = "${var.domain}."
  type         = "CAA"
  ttl          = 3600
  rrdatas      = ["0 issue \"letsencrypt.org\"", "0 issuewild \"letsencrypt.org\""]
}

output "cluster" {
  value = { name = module.cluster.name, location = module.cluster.location, endpoint = module.cluster.endpoint }
}
output "name_servers" {
  description = "Enter these where the domain was bought."
  value       = google_dns_managed_zone.this.name_servers
}
output "installation" {
  description = "For infrastructure/google/NAME/installation. None of it is secret."
  value = {
    project            = var.project
    region             = var.region
    keyRing            = module.keys.ring
    location           = module.cluster.location
    address            = module.network.visitors
    bucket             = module.backups.name
    wildcard           = "*.${var.domain}"
    wildcardDev        = "*.dev.${var.domain}"
    wildcardStaging    = "*.staging.${var.domain}"
    wildcardProduction = "*.production.${var.domain}"
    domain             = var.domain
    portalHost         = "idp.${var.domain}"
    portalUrl          = "https://idp.${var.domain}"
    loginHost          = "login.${var.domain}"
    issuer             = "https://login.${var.domain}/realms/idp"
  }
}
