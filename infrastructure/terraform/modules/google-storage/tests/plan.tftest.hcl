mock_provider "google" {}

variables {
  name     = "p-backups"
  location = "europe-west3"
  key      = "projects/p/locations/l/keyRings/r/cryptoKeys/data"
  days     = 35
  writers  = ["serviceAccount:a@example.com"]
}

run "nobody_can_delete_or_publish_a_copy" {
  command = plan
  assert {
    condition = (google_storage_bucket.this.retention_policy[0].retention_period == "3024000"
    && google_storage_bucket.this.public_access_prevention == "enforced")
    error_message = "Copies can be deleted or published."
  }
  assert {
    condition     = google_storage_bucket_iam_binding.write.role == "roles/storage.objectCreator"
    error_message = "Whoever writes could also delete."
  }
}

run "a_day_is_too_short" {
  command = plan
  variables { days = 1 }
  expect_failures = [var.days]
}
