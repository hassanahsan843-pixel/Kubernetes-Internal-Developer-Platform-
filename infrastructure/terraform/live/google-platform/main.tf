# Argo CD in a cluster at Google. It installs the rest from infrastructure/google in Git.
terraform {
  required_version = "~> 1.17.0"
  required_providers {
    google = { source = "hashicorp/google", version = "8.12.0" }
    helm   = { source = "hashicorp/helm", version = "3.3.0" }
  }
  backend "gcs" { prefix = "platform" } # -backend-config=bucket=PROJECT-terraform
}

variable "project" { type = string }
variable "environment" { type = string }
variable "revision" {
  type    = string
  default = "main"
}

data "terraform_remote_state" "google" {
  backend = "gcs"
  config  = { bucket = "${var.project}-terraform", prefix = "google" }
}

provider "google" { project = var.project }
data "google_client_config" "me" {}

provider "helm" {
  kubernetes = {
    host  = "https://${data.terraform_remote_state.google.outputs.cluster.endpoint}"
    token = data.google_client_config.me.access_token
  }
}

module "argocd" {
  source        = "../../modules/argocd-bootstrap"
  chart_version = "10.20.13"
  values        = file("../../../bootstrap/argocd.yaml")
  repository    = "https://github.com/hassanahsan843-pixel/Kubernetes-Internal-Developer-Platform-.git"
  revision      = var.revision
  path          = "infrastructure/google/${var.environment}/apps"
}
