# A place for copies that whoever writes them can neither change nor delete.
terraform {
  required_version = "~> 1.17.0"
  required_providers {
    google = { source = "hashicorp/google", version = "8.12.0" }
  }
}

variable "name" { type = string }
variable "location" { type = string }
variable "key" { type = string }
variable "days" {
  description = "How long a copy cannot be deleted by anybody. Afterwards it goes by itself."
  type        = number
  validation {
    condition     = var.days >= 7 && var.days <= 365
    error_message = "Use 7 to 365 days."
  }
}
variable "writers" {
  description = "Accounts that add copies and may look which ones there are."
  type        = list(string)
}

resource "google_storage_bucket" "this" {
  name                        = var.name
  location                    = var.location
  storage_class               = "NEARLINE"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false
  versioning { enabled = true }
  encryption { default_kms_key_name = var.key }
  retention_policy { retention_period = var.days * 86400 }
  soft_delete_policy { retention_duration_seconds = 604800 }
  lifecycle_rule {
    condition { age = var.days + 1 }
    action { type = "Delete" }
  }
}

resource "google_storage_bucket_iam_binding" "write" {
  bucket  = google_storage_bucket.this.name
  role    = "roles/storage.objectCreator"
  members = var.writers
}

# Reading is allowed too, because a copy is only trusted after a look at it. All are encrypted.
resource "google_storage_bucket_iam_binding" "read" {
  bucket  = google_storage_bucket.this.name
  role    = "roles/storage.objectViewer"
  members = var.writers
}

output "name" { value = google_storage_bucket.this.name }
