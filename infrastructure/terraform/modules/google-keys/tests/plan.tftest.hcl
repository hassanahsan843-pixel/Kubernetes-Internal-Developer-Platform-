mock_provider "google" {}
mock_provider "random" {}

variables {
  name   = "idp"
  region = "europe-west3"
  users  = { data = ["serviceAccount:a@example.com"], cluster = ["serviceAccount:b@example.com"] }
}

run "keys_change_and_each_has_its_own_users" {
  command = plan
  assert {
    condition     = alltrue([for k in google_kms_crypto_key.this : k.rotation_period == "7776000s"])
    error_message = "A key never changes."
  }
  assert {
    condition     = toset(keys(google_kms_crypto_key_iam_binding.use)) == toset(["data", "cluster"])
    error_message = "Vault's key belongs to Vault alone and is given out elsewhere."
  }
}
