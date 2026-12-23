# What the runner carries with it. Requests never download anything.
terraform {
  required_providers {
    kubernetes = { source = "hashicorp/kubernetes", version = "3.6.0" }
    random     = { source = "hashicorp/random", version = "3.9.1" }
  }
}
