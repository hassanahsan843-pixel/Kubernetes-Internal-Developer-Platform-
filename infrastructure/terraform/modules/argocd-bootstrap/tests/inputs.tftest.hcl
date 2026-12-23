mock_provider "helm" {}

variables {
  chart_version = "10.20.13"
  values        = "{}"
  repository    = "https://example.test/platform.git"
  path          = "platform"
}

run "follows_the_repository" {
  command = plan
  assert {
    condition = (yamldecode(helm_release.platform.values[0]).applications.platform.source
    == { repoURL = "https://example.test/platform.git", targetRevision = "main", path = "platform" })
    error_message = "The application follows something else."
  }
}

run "plain_text_repository_is_refused" {
  command = plan
  variables { repository = "http://example.test/platform.git" }
  expect_failures = [var.repository]
}
