# Layer 2: Argo CD, which installs the rest from Git, and closed namespaces for the data
# that developers request.
terraform {
  required_providers {
    helm       = { source = "hashicorp/helm", version = "3.3.0" }
    kubernetes = { source = "hashicorp/kubernetes", version = "3.6.0" }
  }
  backend "pg" { schema_name = "bootstrap" } # the connection comes from PG_CONN_STR
}

variable "kubeconfig" {
  type    = string
  default = "/work/.kube/idp-internal.yaml"
}

variable "revision" {
  description = "What the cluster follows in the platform repository."
  type        = string
  default     = "main"
}

provider "kubernetes" { config_path = var.kubeconfig }
provider "helm" { kubernetes = { config_path = var.kubeconfig } }

# Argo CD keeps this setting too, but it must find GitHub before it can read anything. When
# Docker's own lookup service was down, a new cluster never got further than this.
resource "kubernetes_config_map_v1_data" "dns" {
  metadata {
    name      = "coredns"
    namespace = "kube-system"
  }
  data  = yamldecode(file("../../../platform/settings/dns.yaml")).data
  force = true
}

module "argocd" {
  depends_on    = [kubernetes_config_map_v1_data.dns]
  source        = "../../modules/argocd-bootstrap"
  chart_version = "10.20.13"
  values        = file("../../../bootstrap/argocd.yaml")
  repository    = "https://github.com/hassanahsan843-pixel/Kubernetes-Internal-Developer-Platform-.git"
  revision      = var.revision
  path          = "infrastructure/platform"
}

module "data" {
  source      = "../../modules/environment"
  for_each    = toset(["dev", "staging", "production"])
  name        = "data-${each.key}"
  environment = each.key
  quota       = { cpu = "1", memory = "3Gi", storage = "40Gi", pods = 12 }
}

# The account that creates requested data. It works in the data namespaces and nowhere else:
# no service, no other Secret and no cluster setting is within its reach.
resource "kubernetes_namespace_v1" "runner" {
  metadata { name = "idp-terraform" }
}

resource "kubernetes_service_account_v1" "runner" {
  metadata {
    name      = "runner"
    namespace = kubernetes_namespace_v1.runner.metadata[0].name
  }
  automount_service_account_token = false
}

resource "kubernetes_secret_v1" "runner" {
  metadata {
    name        = "runner"
    namespace   = kubernetes_namespace_v1.runner.metadata[0].name
    annotations = { "kubernetes.io/service-account.name" = kubernetes_service_account_v1.runner.metadata[0].name }
  }
  type = "kubernetes.io/service-account-token"
}

resource "kubernetes_role_v1" "runner" {
  for_each = module.data
  metadata {
    name      = "runner"
    namespace = each.value.namespace
  }
  rule {
    api_groups = [""]
    resources  = ["services", "secrets"]
    verbs      = ["get", "list", "watch", "create", "update", "patch", "delete"]
  }
  rule {
    api_groups = [""]
    resources  = ["pods", "events", "persistentvolumeclaims"]
    verbs      = ["get", "list", "watch"]
  }
  rule {
    api_groups = ["apps"]
    resources  = ["deployments", "statefulsets"]
    verbs      = ["get", "list", "watch", "create", "update", "patch", "delete"]
  }
  rule {
    api_groups = ["networking.k8s.io"]
    resources  = ["networkpolicies"]
    verbs      = ["get", "list", "watch", "create", "update", "patch", "delete"]
  }
  rule {
    api_groups = ["postgresql.cnpg.io"]
    resources  = ["clusters"]
    verbs      = ["get", "list", "watch", "create", "update", "patch", "delete"]
  }
}

resource "kubernetes_role_binding_v1" "runner" {
  for_each = module.data
  metadata {
    name      = "runner"
    namespace = each.value.namespace
  }
  role_ref {
    api_group = "rbac.authorization.k8s.io"
    kind      = "Role"
    name      = kubernetes_role_v1.runner[each.key].metadata[0].name
  }
  subject {
    kind      = "ServiceAccount"
    name      = kubernetes_service_account_v1.runner.metadata[0].name
    namespace = kubernetes_namespace_v1.runner.metadata[0].name
  }
}

# Terraform reads the shape of custom resources before it plans one.
resource "kubernetes_cluster_role_v1" "runner" {
  metadata { name = "terraform-runner" }
  rule {
    api_groups = ["apiextensions.k8s.io"]
    resources  = ["customresourcedefinitions"]
    verbs      = ["get", "list", "watch"]
  }
}

resource "kubernetes_cluster_role_binding_v1" "runner" {
  metadata { name = "terraform-runner" }
  role_ref {
    api_group = "rbac.authorization.k8s.io"
    kind      = "ClusterRole"
    name      = kubernetes_cluster_role_v1.runner.metadata[0].name
  }
  subject {
    kind      = "ServiceAccount"
    name      = kubernetes_service_account_v1.runner.metadata[0].name
    namespace = kubernetes_namespace_v1.runner.metadata[0].name
  }
}
