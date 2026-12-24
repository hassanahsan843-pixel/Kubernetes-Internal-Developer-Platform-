# S3-compatible storage with one bucket for one service, run by SeaweedFS. The keys are
# written straight to the cluster and never enter a plan or the state.
terraform {
  required_version = "~> 1.17.0"
  required_providers {
    kubernetes = { source = "hashicorp/kubernetes", version = "3.6.0" }
    random     = { source = "hashicorp/random", version = "3.9.1" }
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

locals {
  namespace = "data-${var.environment}"
  sizes     = { small = "192Mi", medium = "384Mi", large = "768Mi" }
  labels    = { "idp/resource" = var.name, "idp/service" = var.service }
  image     = "docker.io/chrislusf/seaweedfs:4.59@sha256:99e4fa17c0e5e449e75faa67957a6216b4c342f9c5ab868474c25d5f028c3aef"
}

ephemeral "random_password" "access" {
  length  = 20
  special = false
}

ephemeral "random_password" "secret" {
  length  = 40
  special = false
}

resource "kubernetes_secret_v1" "this" {
  metadata {
    name      = "${var.name}-app"
    namespace = local.namespace
    labels    = local.labels
  }
  data_wo = {
    access_key = ephemeral.random_password.access.result
    secret_key = ephemeral.random_password.secret.result
    "s3.json" = jsonencode({ identities = [{
      name        = var.service
      credentials = [{ accessKey = ephemeral.random_password.access.result, secretKey = ephemeral.random_password.secret.result }]
      actions     = [for right in ["Read", "Write", "List", "Tagging"] : "${right}:${var.name}"]
    }] })
  }
  data_wo_revision = 1 # a higher number writes new keys
}

resource "kubernetes_stateful_set_v1" "this" {
  metadata {
    name      = var.name
    namespace = local.namespace
    labels    = local.labels
  }
  spec {
    replicas     = 1
    service_name = var.name
    selector { match_labels = { "idp/resource" = var.name } }
    template {
      metadata {
        labels = local.labels
        # New keys restart the storage, which reads them only at the start.
        annotations = {
          "idp/secret"          = kubernetes_secret_v1.this.metadata[0].uid
          "idp/secret-revision" = tostring(kubernetes_secret_v1.this.data_wo_revision)
        }
      }
      spec {
        automount_service_account_token = false
        enable_service_links            = false
        security_context {
          run_as_non_root = true
          run_as_user     = 1000
          run_as_group    = 1000
          fs_group        = 1000
          seccomp_profile { type = "RuntimeDefault" }
        }
        container {
          name    = "seaweedfs"
          image   = local.image
          command = ["weed"]
          args = ["server", "-dir=/data", "-ip=127.0.0.1", "-ip.bind=0.0.0.0", "-master.volumeSizeLimitMB=256",
          "-volume.max=0", "-s3", "-s3.port=8333", "-s3.config=/etc/s3/s3.json"]
          port { container_port = 8333 }
          resources {
            requests = { cpu = "50m", memory = local.sizes[var.size] }
            limits   = { memory = local.sizes[var.size] }
          }
          # Ready once the bucket exists, which the first check creates.
          readiness_probe {
            exec { command = ["sh", "-c", "echo 's3.bucket.list' | weed shell -master=127.0.0.1:9333 2>/dev/null | grep -qw '${var.name}' || echo 's3.bucket.create -name ${var.name}' | weed shell -master=127.0.0.1:9333"] }
            initial_delay_seconds = 5
            period_seconds        = 15
            timeout_seconds       = 10
            failure_threshold     = 4
          }
          liveness_probe {
            tcp_socket { port = 8333 }
            initial_delay_seconds = 30
            period_seconds        = 10
            failure_threshold     = 6
          }
          security_context {
            # The provider would otherwise send false here, which overrides the pod's own rule.
            run_as_non_root            = true
            allow_privilege_escalation = false
            read_only_root_filesystem  = true
            capabilities { drop = ["ALL"] }
          }
          volume_mount {
            name       = "data"
            mount_path = "/data"
          }
          volume_mount {
            name       = "tmp"
            mount_path = "/tmp"
          }
          volume_mount {
            name       = "config"
            mount_path = "/etc/s3"
            read_only  = true
          }
        }
        volume {
          name = "tmp"
          empty_dir { size_limit = "64Mi" }
        }
        volume {
          name = "config"
          secret {
            secret_name  = kubernetes_secret_v1.this.metadata[0].name
            default_mode = "0440"
            items {
              key  = "s3.json"
              path = "s3.json"
            }
          }
        }
      }
    }
    volume_claim_template {
      metadata {
        name   = "data"
        labels = local.labels
      }
      spec {
        access_modes = ["ReadWriteOnce"]
        resources { requests = { storage = "${var.storage_gb}Gi" } }
      }
    }
    persistent_volume_claim_retention_policy {
      when_deleted = "Delete" # deleting asks for a second confirmation first
      when_scaled  = "Retain"
    }
  }
}

resource "kubernetes_service_v1" "this" {
  metadata {
    name      = var.name
    namespace = local.namespace
    labels    = local.labels
  }
  spec {
    selector = { "idp/resource" = var.name }
    port { port = 8333 }
  }
}

resource "kubernetes_network_policy_v1" "access" {
  metadata {
    name      = var.name
    namespace = local.namespace
    labels    = local.labels
  }
  spec {
    pod_selector { match_labels = { "idp/resource" = var.name } }
    policy_types = ["Ingress"]
    ingress {
      from {
        namespace_selector { match_labels = { "kubernetes.io/metadata.name" = "${var.service}-${var.environment}" } }
        pod_selector { match_labels = { "app" = var.service } }
      }
      ports { port = "8333" }
    }
  }
}

output "connection" {
  description = "Where to connect. The secret is named, never shown."
  value = {
    host     = "${var.name}.${local.namespace}.svc"
    port     = 8333
    database = var.name
    secret   = { namespace = local.namespace, name = "${var.name}-app" }
  }
}
