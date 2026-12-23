# Argo CD and the one application that brings in everything else from Git.
terraform {
  required_version = "~> 1.17.0"
  required_providers {
    helm = { source = "hashicorp/helm", version = "3.3.0" }
  }
}

variable "chart_version" {
  description = "Version of the argo-cd chart."
  type        = string
}

variable "values" {
  description = "Settings for Argo CD, as YAML."
  type        = string
}

variable "repository" {
  description = "Git repository that describes the platform."
  type        = string
  validation {
    condition     = startswith(var.repository, "https://")
    error_message = "Use an https address."
  }
}

variable "revision" {
  description = "Branch, tag or commit to follow."
  type        = string
  default     = "main"
}

variable "path" {
  description = "Folder with the applications."
  type        = string
}

resource "helm_release" "argocd" {
  name             = "argocd"
  namespace        = "argocd"
  create_namespace = true
  repository       = "https://argoproj.github.io/argo-helm"
  chart            = "argo-cd"
  version          = var.chart_version
  values           = [var.values]
  timeout          = 900
}

# A second release, because the kind Application only exists once the first is installed.
resource "helm_release" "platform" {
  name       = "platform"
  namespace  = "argocd"
  repository = "https://argoproj.github.io/argo-helm"
  chart      = "argocd-apps"
  version    = "2.0.10"
  depends_on = [helm_release.argocd]

  values = [yamlencode({
    applications = {
      platform = {
        namespace = "argocd"
        project   = "default"
        source = {
          repoURL        = var.repository
          targetRevision = var.revision
          path           = var.path
        }
        destination = { server = "https://kubernetes.default.svc", namespace = "argocd" }
        syncPolicy = {
          automated = { selfHeal = true, prune = false }
          # A fresh cluster downloads everything first, so keep trying.
          retry = { limit = -1, backoff = { duration = "10s", factor = 2, maxDuration = "1m" } }
        }
      }
    }
  })]
}

output "version" {
  value = helm_release.argocd.version
}
