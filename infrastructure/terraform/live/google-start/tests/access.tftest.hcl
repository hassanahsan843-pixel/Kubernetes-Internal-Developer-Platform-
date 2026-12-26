mock_provider "google" {}
mock_provider "google-beta" {}

variables {
  project         = "p"
  environment     = "production"
  repository      = "owner/name"
  billing_account = "000000-000000-000000"
  budget          = 50
}

run "only_main_of_this_repository_may_sign_in" {
  command = plan
  assert {
    condition     = google_iam_workload_identity_pool_provider.github.attribute_condition == "assertion.repository == 'owner/name' && assertion.ref == 'refs/heads/main'"
    error_message = "Another repository or branch may sign in."
  }
  assert {
    condition     = length([for r in google_project_iam_member.job : r if r.role == "roles/owner" || r.role == "roles/editor"]) == 0
    error_message = "GitHub gets everything."
  }
}
