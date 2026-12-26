# Keys that never leave Google's key service. Deleting one destroys everything it locks, so Google
# waits 30 days, in which it can be brought back.
terraform {
  required_version = "~> 1.17.0"
  required_providers {
    google = { source = "hashicorp/google", version = "8.12.0" }
    random = { source = "hashicorp/random", version = "3.9.1" }
  }
}

variable "name" { type = string }
variable "region" { type = string }
variable "users" {
  description = "Which accounts may use which key, for example { data = [\"serviceAccount:...\"] }."
  type        = map(list(string))
}

# Google never forgets the name of a key ring, so a second installation needs another one.
resource "random_id" "this" { byte_length = 3 }

resource "google_kms_key_ring" "this" {
  name     = "${var.name}-${random_id.this.hex}"
  location = var.region
}

resource "google_kms_crypto_key" "this" {
  for_each                   = toset(["vault", "cluster", "data"])
  name                       = each.key
  key_ring                   = google_kms_key_ring.this.id
  rotation_period            = "7776000s" # 90 days. Older versions still open what they locked
  destroy_scheduled_duration = "2592000s"
}

resource "google_kms_crypto_key_iam_binding" "use" {
  for_each      = var.users
  crypto_key_id = google_kms_crypto_key.this[each.key].id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  members       = each.value
}

output "ring" { value = google_kms_key_ring.this.name }
output "vault" { value = google_kms_crypto_key.this["vault"].id }
# Only known once somebody may use them, so whatever needs a key waits for that.
output "keys" {
  value = { for name, _ in google_kms_crypto_key_iam_binding.use : name => google_kms_crypto_key.this[name].id }
}
