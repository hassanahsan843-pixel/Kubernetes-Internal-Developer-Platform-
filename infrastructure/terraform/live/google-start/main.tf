# Once for each Google project, by its owner, on their own computer: a place for Terraform's state,
# the sign-in for GitHub without any stored key, and an alarm for the costs.
# See docs/operations/google-cloud.md.
terraform {
  required_version = "~> 1.17.0"
  required_providers {
    google      = { source = "hashicorp/google", version = "8.12.0" }
    google-beta = { source = "hashicorp/google-beta", version = "8.12.0" }
  }
}

variable "project" { type = string }
variable "region" {
  type    = string
  default = "europe-west3"
}
variable "environment" {
  type = string
  validation {
    condition     = contains(["development", "staging", "production"], var.environment)
    error_message = "Use development, staging or production."
  }
}
variable "repository" {
  description = "The only repository that may change this project."
  type        = string
  default     = "hassanahsan843-pixel/Kubernetes-Internal-Developer-Platform-"
}
variable "billing_account" { type = string }
variable "budget" {
  description = "Per month, in the currency of the billing account. An alarm, not a limit: Google goes on."
  type        = number
}

provider "google" {
  project               = var.project
  region                = var.region
  billing_project       = var.project
  user_project_override = true
}

provider "google-beta" { project = var.project }

data "google_project" "this" {}

resource "google_project_service" "this" {
  for_each = toset([
    "billingbudgets", "cloudkms", "cloudresourcemanager", "compute", "container", "dns", "iam",
    "iamcredentials", "secretmanager", "servicenetworking", "serviceusage", "sqladmin", "storage", "sts",
  ])
  service            = "${each.key}.googleapis.com"
  disable_on_destroy = false
}

# The account that Cloud SQL uses to open its key. It does not exist until somebody asks for it.
resource "google_project_service_identity" "sql" {
  provider   = google-beta
  service    = "sqladmin.googleapis.com"
  depends_on = [google_project_service.this]
}

resource "google_storage_bucket" "state" {
  name                        = "${var.project}-terraform"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  versioning { enabled = true }
  lifecycle_rule {
    condition { num_newer_versions = 30 }
    action { type = "Delete" }
  }
  lifecycle { prevent_destroy = true }
}

resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "github"
  depends_on                = [google_project_service.this]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github"
  attribute_mapping                  = { "google.subject" = "assertion.sub" }
  attribute_condition                = "assertion.repository == '${var.repository}' && assertion.ref == 'refs/heads/main'"
  oidc { issuer_uri = "https://token.actions.githubusercontent.com" }
}

locals {
  # GitHub proves which of its environments a job runs in. "google-NAME" waits for a person.
  jobs = { plan = "google-plan", apply = "google-${var.environment}" }
  roles = {
    plan = ["roles/viewer", "roles/iam.securityReviewer"]
    apply = [
      "roles/cloudkms.admin", "roles/cloudsql.admin", "roles/compute.networkAdmin", "roles/container.admin",
      "roles/dns.admin", "roles/iam.serviceAccountAdmin", "roles/iam.serviceAccountUser",
      "roles/resourcemanager.projectIamAdmin", "roles/secretmanager.admin",
      "roles/servicenetworking.networksAdmin", "roles/serviceusage.serviceUsageConsumer", "roles/storage.admin",
    ]
  }
}

resource "google_service_account" "job" {
  for_each   = local.jobs
  account_id = "terraform-${each.key}"
  depends_on = [google_project_service.this]
}

resource "google_service_account_iam_binding" "job" {
  for_each           = local.jobs
  service_account_id = google_service_account.job[each.key].name
  role               = "roles/iam.workloadIdentityUser"
  members            = ["principal://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/subject/repo:${var.repository}:environment:${each.value}"]
}

resource "google_project_iam_member" "job" {
  for_each = merge([for job, roles in local.roles : { for role in roles : "${job} ${role}" => { job = job, role = role } }]...)
  project  = var.project
  role     = each.value.role
  member   = google_service_account.job[each.value.job].member
}

resource "google_storage_bucket_iam_member" "state" {
  for_each = { plan = "roles/storage.objectViewer", apply = "roles/storage.objectAdmin" }
  bucket   = google_storage_bucket.state.name
  role     = each.value
  member   = google_service_account.job[each.key].member
}

resource "google_billing_budget" "this" {
  billing_account = var.billing_account
  display_name    = "Developer platform ${var.environment}"
  budget_filter { projects = ["projects/${data.google_project.this.number}"] }
  amount {
    specified_amount { units = tostring(var.budget) }
  }
  dynamic "threshold_rules" {
    for_each = [0.5, 0.8, 1.0]
    content { threshold_percent = threshold_rules.value }
  }
  threshold_rules {
    threshold_percent = 1.0
    spend_basis       = "FORECASTED_SPEND"
  }
  depends_on = [google_project_service.this]
}

output "github_variables" {
  description = "For the variables of the repository on GitHub."
  value = {
    "GOOGLE_PROJECT_${upper(var.environment)}"  = var.project
    "GOOGLE_PROVIDER_${upper(var.environment)}" = google_iam_workload_identity_pool_provider.github.name
  }
}
