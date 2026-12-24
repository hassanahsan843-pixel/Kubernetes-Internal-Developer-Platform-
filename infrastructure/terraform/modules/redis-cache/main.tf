# A Redis cache for one service. It is only a cache: its content is lost when it restarts.
# The password is written straight to the cluster and never enters a plan or the state.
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

locals {
  namespace = "data-${var.environment}"
  sizes = {
    small  = { memory = "96Mi", keep = "64mb" }
    medium = { memory = "192Mi", keep = "144mb" }
    large  = { memory = "384Mi", keep = "320mb" }
  }
  size   = local.sizes[var.size]
  labels = { "idp/resource" = var.name, "idp/service" = var.service }
}

ephemeral "random_password" "this" {
  length  = 32
  special = false
}

resource "kubernetes_secret_v1" "this" {
  metadata {
    name      = "${var.name}-app"
    namespace = local.namespace
    labels    = local.labels
  }
  data_wo = {
    password     = ephemeral.random_password.this.result
    "redis.conf" = <<-EOT
      requirepass ${ephemeral.random_password.this.result}
      maxmemory ${local.size.keep}
      maxmemory-policy allkeys-lru
      save ""
      appendonly no
      protected-mode yes
    EOT
  }
  # A higher number writes a new password. The size is part of the same file.
  data_wo_revision = { small = 1, medium = 2, large = 3 }[var.size]
}

resource "kubernetes_deployment_v1" "this" {
  metadata {
    name      = var.name
    namespace = local.namespace
    labels    = local.labels
  }
  spec {
    replicas = 1
    selector { match_labels = { "idp/resource" = var.name } }
    strategy { type = "Recreate" }
    template {
      metadata {
        labels = local.labels
        # A new or changed password restarts the cache, which reads it only at the start.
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
          run_as_user     = 999
          run_as_group    = 1000
          fs_group        = 1000
          seccomp_profile { type = "RuntimeDefault" }
        }
        container {
          name    = "redis"
          image   = "docker.io/library/redis:8.12.2-alpine@sha256:7c001f908c1ff6b7cb87fabf75dce17abea4de0f4a4a1e26d94a43a7c2a4ddb2"
          command = ["redis-server", "/etc/redis/redis.conf"]
          port { container_port = 6379 }
          resources {
            requests = { cpu = "20m", memory = local.size.memory }
            limits   = { memory = local.size.memory }
          }
          readiness_probe {
            tcp_socket { port = 6379 }
            period_seconds = 5
          }
          liveness_probe {
            tcp_socket { port = 6379 }
            period_seconds    = 10
            failure_threshold = 6
          }
          security_context {
            # The provider would otherwise send false here, which overrides the pod's own rule.
            run_as_non_root            = true
            allow_privilege_escalation = false
            read_only_root_filesystem  = true
            capabilities { drop = ["ALL"] }
          }
          volume_mount {
            name       = "config"
            mount_path = "/etc/redis"
            read_only  = true
          }
          volume_mount {
            name       = "data"
            mount_path = "/data"
          }
        }
        volume {
          name = "config"
          secret {
            secret_name  = kubernetes_secret_v1.this.metadata[0].name
            default_mode = "0440"
            items {
              key  = "redis.conf"
              path = "redis.conf"
            }
          }
        }
        volume {
          name = "data"
          empty_dir { size_limit = "16Mi" }
        }
      }
    }
  }
  timeouts {
    create = "5m"
    update = "5m"
    delete = "5m"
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
    port { port = 6379 }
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
      ports { port = "6379" }
    }
  }
}

output "connection" {
  description = "Where to connect. The secret is named, never shown."
  value = {
    host     = "${var.name}.${local.namespace}.svc"
    port     = 6379
    database = "0"
    secret   = { namespace = local.namespace, name = "${var.name}-app" }
  }
}
