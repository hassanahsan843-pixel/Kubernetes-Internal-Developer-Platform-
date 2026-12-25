# Layer 1: the cluster. Git describes what runs in it, so it can always be made again.
# Only the content of requested databases and storage goes with it.
terraform {
  backend "pg" { schema_name = "cluster" } # the connection comes from PG_CONN_STR
}

module "cluster" {
  source     = "../../modules/kind-cluster"
  name       = "idp"
  node_image = "kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed"
  ports      = { api = 26443, http = 28080, https = 28443 }
  # With 2560 each, the nodes had no room to keep programs in memory and read them from disk again.
  memory_mb = { control_plane = 2816, worker = 4608 }
}

output "kubeconfig" {
  value     = module.cluster.kubeconfig
  sensitive = true
}
