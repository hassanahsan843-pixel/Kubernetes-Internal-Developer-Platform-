# A PostgreSQL database for one service, run by CloudNativePG. The operator creates the
# password inside the cluster, so it is never in a plan or in the state.
terraform {
  required_version = "~> 1.17.0"
  required_providers {
    kubernetes = { source = "hashicorp/kubernetes", version = "3.6.0" }
  }
}

variable "name" {
  description = "Name of the resource, unique in its environment."
  type        = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,28}[a-z0-9]$", var.name))
    error_message = "Use 3 to 30 lowercase letters, digits or hyphens."
  }
}

variable "service" {
  description = "The service that uses it. No other service can connect."
  type        = string
}

variable "environment" {
  description = "dev, staging or production."
  type        = string
  validation {
    condition     = contains(["dev", "staging", "production"], var.environment)
    error_message = "Use dev, staging or production."
  }
}

variable "size" {
  description = "small, medium or large."
  type        = string
  default     = "small"
  validation {
    condition     = contains(["small", "medium", "large"], var.size)
    error_message = "Use small, medium or large."
  }
}

variable "storage_gb" {
  description = "Disk size. It can grow later but never shrink."
  type        = number
  default     = 1
  validation {
    condition     = var.storage_gb >= 1 && var.storage_gb <= 20 && floor(var.storage_gb) == var.storage_gb
    error_message = "Use a whole number from 1 to 20."
  }
}

variable "copies" {
  description = "1, or 2 to keep a standby that takes over when the first fails."
  type        = number
  default     = 1
  validation {
    condition     = contains([1, 2], var.copies)
    error_message = "Use 1 or 2."
  }
}

locals {
  namespace = "data-${var.environment}"
  sizes = {
    small  = { cpu = "50m", memory = "256Mi", connections = "50", buffers = "64MB" }
    medium = { cpu = "100m", memory = "512Mi", connections = "100", buffers = "128MB" }
    large  = { cpu = "250m", memory = "1Gi", connections = "200", buffers = "256MB" }
  }
  size   = local.sizes[var.size]
  labels = { "idp/resource" = var.name, "idp/service" = var.service }
}

resource "kubernetes_manifest" "cluster" {
  manifest = {
    apiVersion = "postgresql.cnpg.io/v1"
    kind       = "Cluster"
    metadata   = { name = var.name, namespace = local.namespace, labels = local.labels }
    spec = {
      instances             = var.copies
      imageName             = "ghcr.io/cloudnative-pg/postgresql:18-minimal-trixie@sha256:ab3f69f6704b134a409636e74c0f7f6c6550826511687d9ae720ff0488612da0"
      enableSuperuserAccess = false
      inheritedMetadata     = { labels = local.labels }
      bootstrap             = { initdb = { database = "app", owner = "app", dataChecksums = true } }
      storage               = { size = "${var.storage_gb}Gi" }
      resources = {
        requests = { cpu = local.size.cpu, memory = local.size.memory }
        limits   = { memory = local.size.memory }
      }
      postgresql = {
        parameters = {
          max_connections = local.size.connections
          shared_buffers  = local.size.buffers
        }
        # Every connection from outside the pod is encrypted.
        pg_hba = ["hostnossl all all all reject"]
      }
    }
  }

  # The operator adds its own defaults to this list. The first two names are the provider's own.
  computed_fields = ["metadata.labels", "metadata.annotations", "spec.postgresql.parameters"]

  # Finished means that the database accepts connections, not only that it was asked for.
  wait {
    condition {
      type   = "Ready"
      status = "True"
    }
  }
  timeouts {
    create = "10m"
    update = "10m"
    delete = "5m"
  }
  depends_on = [kubernetes_network_policy_v1.access]
}

resource "kubernetes_network_policy_v1" "access" {
  metadata {
    name      = var.name
    namespace = local.namespace
    labels    = local.labels
  }
  spec {
    pod_selector { match_labels = { "idp/resource" = var.name } }
    policy_types = ["Ingress", "Egress"]
    ingress {
      from {
        namespace_selector { match_labels = { "kubernetes.io/metadata.name" = "${var.service}-${var.environment}" } }
        pod_selector { match_labels = { "app" = var.service } }
      }
      from {
        pod_selector { match_labels = { "idp/resource" = var.name } } # standby copies
      }
      ports { port = "5432" }
    }
    ingress { # the operator asks each copy how it is doing
      from {
        namespace_selector { match_labels = { "kubernetes.io/metadata.name" = "cnpg-system" } }
      }
      from {
        pod_selector { match_labels = { "idp/resource" = var.name } }
      }
      ports { port = "8000" }
      ports { port = "5432" }
    }
    egress { # each copy reports its state to the cluster's API
      ports { port = "6443" }
    }
    egress {
      to {
        pod_selector { match_labels = { "idp/resource" = var.name } }
      }
    }
  }
}

output "connection" {
  description = "Where to connect. The secret is named, never shown."
  value = {
    host     = "${var.name}-rw.${local.namespace}.svc"
    port     = 5432
    database = "app"
    secret   = { namespace = local.namespace, name = "${var.name}-app" }
  }
}
