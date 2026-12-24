# The local cluster: one control plane and two workers. Every port binds to 127.0.0.1.
terraform {
  required_version = "~> 1.17.0"
  required_providers {
    kind = { source = "tehcyx/kind", version = "0.13.0" }
  }
}

variable "name" {
  description = "Cluster name, also the prefix of its node containers."
  type        = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,20}$", var.name))
    error_message = "Use 2 to 21 lowercase letters, digits or hyphens."
  }
}

variable "node_image" {
  description = "Node image. It must name a digest."
  type        = string
  validation {
    condition     = can(regex("@sha256:[0-9a-f]{64}$", var.node_image))
    error_message = "Name the image by digest."
  }
}

variable "ports" {
  description = "Ports on this computer."
  type        = object({ api = number, http = number, https = number })
  validation {
    condition     = alltrue([for p in values(var.ports) : p >= 1024 && p < 65536]) && length(distinct(values(var.ports))) == 3
    error_message = "Use three different ports from 1024 to 65535."
  }
}

variable "memory_mb" {
  description = "Hard limits, so this cluster cannot starve other containers on the machine."
  type        = object({ control_plane = number, worker = number })
  validation {
    condition     = var.memory_mb.control_plane >= 2048 && var.memory_mb.worker >= 1536
    error_message = "The control plane needs 2048 MB and a worker 1536 MB."
  }
}

locals {
  nodes = {
    "${var.name}-control-plane" = var.memory_mb.control_plane
    "${var.name}-worker"        = var.memory_mb.worker
    "${var.name}-worker2"       = var.memory_mb.worker
  }
}

resource "kind_cluster" "this" {
  name           = var.name
  node_image     = var.node_image
  wait_for_ready = true

  kind_config {
    kind        = "Cluster"
    api_version = "kind.x-k8s.io/v1alpha4"

    networking {
      api_server_address = "127.0.0.1"
      api_server_port    = var.ports.api
    }

    node {
      role = "control-plane"
      # Stops the API server from taking the whole node. It really needs about 600 MB. A limit
      # below that makes it clean its memory without a pause and use several processor cores.
      kubeadm_config_patches = [yamlencode({
        kind      = "ClusterConfiguration"
        apiServer = { extraEnvs = [{ name = "GOMEMLIMIT", value = "1200MiB" }] }
      })]
      extra_port_mappings {
        container_port = 30080
        host_port      = var.ports.http
        listen_address = "127.0.0.1"
        protocol       = "TCP"
      }
      extra_port_mappings {
        container_port = 30443
        host_port      = var.ports.https
        listen_address = "127.0.0.1"
        protocol       = "TCP"
      }
    }
    node { role = "worker" }
    node { role = "worker" }
  }
}

# kind cannot set these itself. Docker's own lookup service can stop for hours, so each
# node also gets a second server.
resource "terraform_data" "node" {
  for_each = local.nodes
  input    = { node = each.key, memory = each.value, cluster = kind_cluster.this.id }

  triggers_replace = [each.value, kind_cluster.this.endpoint]

  provisioner "local-exec" {
    command = <<-EOT
      set -e
      docker update --memory ${each.value}m --memory-swap ${each.value}m ${each.key}
      docker exec ${each.key} sh -c 'grep -q 1.1.1.1 /etc/resolv.conf || echo nameserver 1.1.1.1 >> /etc/resolv.conf'
    EOT
  }
}

output "kubeconfig" {
  description = "Administrator access, for this computer's own port."
  value       = kind_cluster.this.kubeconfig
  sensitive   = true
}

output "endpoint" {
  value = kind_cluster.this.endpoint
}
